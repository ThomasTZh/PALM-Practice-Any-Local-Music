/**
 * Ranged PCM fetch core (t2).
 *
 * Fetches one ranged chunk of interleaved f32le PCM for one source and
 * either writes it into the caller's SharedArrayBuffer ring (shared
 * path) or returns deinterleaved channel arrays for transfer to the
 * worklet (transfer path). Both paths are exercised by the tests; the
 * browser picks shared memory when available and falls back to transfer.
 *
 * Generation discipline: every fetch records the generation it started
 * under; a seek that bumps the generation makes the in-flight result
 * throw `StaleGenerationError`, so no stale audio can be enqueued after
 * a seek. Range responses are validated at the boundary (whole frames,
 * HTTP status, 416) before they reach the audio thread.
 */

import {
  BYTES_PER_SAMPLE,
  deinterleaveF32le,
  frameRangeToBytes,
  viewSharedRing,
  writeSharedRing,
  type SharedRing,
} from "./pcm";

export class StaleGenerationError extends Error {
  constructor() {
    super("fetch generation is stale");
    this.name = "StaleGenerationError";
  }
}

/** Byte fetcher: the inclusive end byte mirrors HTTP `Range`. */
export type FetchBytes = (
  url: string,
  startByte: number,
  endByteInclusive: number,
  signal?: AbortSignal,
) => Promise<ArrayBuffer>;

export interface FetchedChunk {
  /** Stream frame of the first returned frame. */
  startFrame: number;
  frames: number;
  /** Transfer path only; absent on the shared path (bytes went to the ring). */
  channels?: Float32Array[];
}

const CONTENT_RANGE_PATTERN = /^bytes\s+(\d+)-(\d+)\/(\d+|\*)$/i;

function isAbortError(error: unknown): boolean {
  return (
    error instanceof Error &&
    (error.name === "AbortError" || /aborted/i.test(error.message))
  );
}

function isTransientRangeError(error: unknown): boolean {
  if (
    error instanceof StaleGenerationError ||
    error instanceof RangeError ||
    isAbortError(error)
  ) {
    return false;
  }
  if (error instanceof TypeError) return true;
  if (error instanceof Error) {
    return /HTTP 5\d\d|network|timeout|failed to fetch|load failed/i.test(
      error.message,
    );
  }
  return false;
}

/**
 * Default `FetchBytes`: HTTP Range over the source URL. Requires `206 Partial
 * Content`, bypasses the HTTP cache so overlapping ranges cannot collide in
 * Safari, validates `Content-Range` when supplied, and rejects oversized or
 * misaligned payloads before they reach the audio thread.
 */
export const fetchBytesWithRange: FetchBytes = async (
  url,
  startByte,
  endByteInclusive,
  signal,
) => {
  const response = await fetch(url, {
    cache: "no-store",
    headers: { Range: `bytes=${startByte}-${endByteInclusive}` },
    ...(signal ? { signal } : {}),
  });
  if (response.status === 416) {
    throw new RangeError("the requested byte range is not satisfiable");
  }
  if (!response.ok) {
    throw new Error(`asset bytes failed (HTTP ${response.status})`);
  }
  if (response.status !== 206) {
    throw new Error(
      `expected 206 Partial Content for range bytes=${startByte}-${endByteInclusive}, got HTTP ${response.status}`,
    );
  }
  const maxBytes = endByteInclusive - startByte + 1;
  const contentRange = response.headers.get("content-range");
  let expectedBytes: number | null = null;
  if (contentRange !== null) {
    const match = CONTENT_RANGE_PATTERN.exec(contentRange.trim());
    if (!match) {
      throw new Error(`malformed Content-Range header: ${contentRange}`);
    }
    const respStart = Number(match[1]);
    const respEnd = Number(match[2]);
    if (
      respStart !== startByte ||
      respEnd < respStart ||
      respEnd > endByteInclusive
    ) {
      throw new Error(
        `unexpected Content-Range ${contentRange} for bytes=${startByte}-${endByteInclusive}`,
      );
    }
    expectedBytes = respEnd - respStart + 1;
  }
  const buffer = await response.arrayBuffer();
  if (expectedBytes !== null && buffer.byteLength !== expectedBytes) {
    throw new Error(
      `range body length ${buffer.byteLength} does not match Content-Range (${expectedBytes} bytes)`,
    );
  }
  if (buffer.byteLength > maxBytes) {
    throw new Error(
      `range body length ${buffer.byteLength} exceeds requested ${maxBytes} bytes`,
    );
  }
  return buffer;
};

export interface RangedPcmFetcherOptions {
  url: string;
  channelCount: number;
  fetchBytes?: FetchBytes;
}

/**
 * One source's ranged fetcher. `setGeneration` is the stale-audio barrier and
 * aborts any in-flight HTTP request for the superseded generation;
 * `attachShared` switches the destination to a SAB ring.
 */
export class RangedPcmFetcher {
  readonly url: string;
  readonly channelCount: number;
  readonly fetchBytes: FetchBytes;
  private ring: SharedRing | null = null;
  private generation = -1;
  private abortController: AbortController | null = null;

  constructor({
    url,
    channelCount,
    fetchBytes = fetchBytesWithRange,
  }: RangedPcmFetcherOptions) {
    if (!(channelCount >= 1)) throw new RangeError("channelCount must be >= 1");
    this.url = url;
    this.channelCount = channelCount;
    this.fetchBytes = fetchBytes;
  }

  get shared(): boolean {
    return this.ring !== null;
  }

  get ringView(): SharedRing | null {
    return this.ring;
  }

  attachShared(sab: SharedArrayBuffer): SharedRing {
    this.ring = viewSharedRing(sab, this.channelCount);
    return this.ring;
  }

  abort(): void {
    this.abortController?.abort();
    this.abortController = null;
  }

  setGeneration(generation: number): void {
    this.abortController?.abort();
    this.abortController = new AbortController();
    this.generation = generation;
  }

  get currentGeneration(): number {
    return this.generation;
  }

  /**
   * Fetch `[startFrame, endFrame)` for the current generation.
   * On the shared path the bytes are copied into the ring and only the
   * written frame count is returned (0 means the ring is full: normal
   * backpressure, retry later).
   */
  async fetchRange(
    startFrame: number,
    endFrame: number,
  ): Promise<FetchedChunk> {
    const generation = this.generation;
    const start = Math.floor(startFrame);
    const end = Math.floor(endFrame);
    const { startByte, endByte } = frameRangeToBytes(
      start,
      end,
      this.channelCount,
    );
    if (!this.abortController) {
      this.abortController = new AbortController();
    }
    const signal = this.abortController.signal;
    let bytes: ArrayBuffer;
    try {
      bytes = await this.fetchBytes(this.url, startByte, endByte, signal);
    } catch (error) {
      if (
        signal.aborted ||
        generation !== this.generation ||
        isAbortError(error)
      ) {
        throw new StaleGenerationError();
      }
      if (!isTransientRangeError(error)) {
        throw error;
      }
      try {
        bytes = await this.fetchBytes(this.url, startByte, endByte, signal);
      } catch (retryError) {
        if (
          signal.aborted ||
          generation !== this.generation ||
          isAbortError(retryError)
        ) {
          throw new StaleGenerationError();
        }
        throw retryError;
      }
    }
    if (signal.aborted || generation !== this.generation) {
      throw new StaleGenerationError();
    }
    const bytesPerFrame = BYTES_PER_SAMPLE * this.channelCount;
    const maxBytes = Math.max(0, end - start) * bytesPerFrame;
    if (bytes.byteLength > maxBytes) {
      throw new RangeError(
        `range response (${bytes.byteLength} bytes) exceeds requested ${maxBytes} bytes`,
      );
    }
    if (bytes.byteLength % bytesPerFrame !== 0) {
      throw new RangeError("range response is not a whole number of frames");
    }
    if (this.ring) {
      const frames = writeSharedRing(this.ring, bytes);
      return { startFrame: start, frames };
    }
    const channels = deinterleaveF32le(bytes, this.channelCount);
    return {
      startFrame: start,
      frames: channels.length > 0 ? channels[0].length : 0,
      channels,
    };
  }
}
