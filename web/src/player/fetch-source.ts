/**
 * Main-thread PCM source facade (t2).
 *
 * Two interchangeable implementations behind one interface:
 * - `WorkerPcmSource` posts range jobs to `fetch-worker.ts` (browsers).
 * - `DirectPcmSource` runs the identical `RangedPcmFetcher` on the main
 *   thread (Node tests, or any environment without `Worker`).
 *
 * The transport only sees frame ranges in, a frame count (shared path)
 * or channel arrays (transfer path) out. A seek bumps the generation;
 * in-flight work for the old generation resolves as stale and is
 * dropped, so no stale audio can reach the ring after a reposition.
 */

import { acknowledgeSharedFlush, type SharedRing } from "./pcm";
import {
  RangedPcmFetcher,
  StaleGenerationError,
  type FetchBytes,
  type FetchedChunk,
} from "./fetch-core";

export type PcmMode = "shared" | "transfer";

export interface PcmSource {
  readonly mode: PcmMode;
  /** Ring view on the shared path; null on transfer. */
  readonly ring: SharedRing | null;
  setGeneration(generation: number): void;
  fetchRange(startFrame: number, endFrame: number): Promise<FetchedChunk>;
  acknowledgeFlush(generation: number, baseFrame: number): Promise<void>;
  stop(): void;
  dispose(): void;
}

export interface WorkerLike {
  postMessage(message: unknown, transfer?: Transferable[]): void;
  onmessage: ((event: { data: unknown }) => void) | null;
  onerror?: ((event: { message?: string; error?: unknown }) => void) | null;
  terminate(): void;
}

const WORKER_INIT_TIMEOUT_MS = 5_000;

export interface PcmSourceOptions {
  url: string;
  channelCount: number;
  /** When present the source writes into this ring (shared path). */
  sab?: SharedArrayBuffer;
  fetchBytes?: FetchBytes;
  /** Injectable for tests; returning null selects the direct source. */
  workerFactory?: (() => WorkerLike | null) | null;
  /** Handshake timeout before falling back to DirectPcmSource. */
  workerInitTimeoutMs?: number;
}

interface PendingFetch {
  resolve: (chunk: FetchedChunk) => void;
  reject: (error: unknown) => void;
}

function defaultWorkerFactory(): WorkerLike | null {
  if (typeof Worker === "undefined") return null;
  return new Worker(new URL("./fetch-worker.ts", import.meta.url), {
    type: "module",
  }) as unknown as WorkerLike;
}

/** Worker-backed source (browser production path). */
export class WorkerPcmSource implements PcmSource {
  readonly mode: PcmMode;
  readonly ring: SharedRing | null = null;
  private nextId = 0;
  private readonly pending = new Map<number, PendingFetch>();
  private ready: {
    resolve: () => void;
    reject: (error: unknown) => void;
  } | null = null;
  private flush: {
    resolve: () => void;
    reject: (error: unknown) => void;
  } | null = null;

  private readyTimer: ReturnType<typeof setTimeout> | null = null;

  private constructor(
    private readonly worker: WorkerLike,
    shared: boolean,
  ) {
    this.mode = shared ? "shared" : "transfer";
    worker.onmessage = (event) => this.onMessage(event.data);
    worker.onerror = (event) => {
      const message =
        typeof event?.message === "string" && event.message.trim().length > 0
          ? event.message
          : event?.error instanceof Error
            ? event.error.message
            : "PCM fetch worker error";
      this.failAll(new Error(message));
    };
  }

  private clearReadyTimer(): void {
    if (this.readyTimer !== null) {
      clearTimeout(this.readyTimer);
      this.readyTimer = null;
    }
  }

  private failAll(error: Error): void {
    this.clearReadyTimer();
    for (const pending of this.pending.values()) pending.reject(error);
    this.pending.clear();
    this.ready?.reject(error);
    this.ready = null;
    this.flush?.reject(error);
    this.flush = null;
  }

  static async create(
    worker: WorkerLike,
    options: PcmSourceOptions,
    shared: boolean,
  ): Promise<WorkerPcmSource> {
    const source = new WorkerPcmSource(worker, shared);
    await source.init(options);
    return source;
  }

  private init(options: PcmSourceOptions): Promise<void> {
    const timeoutMs = options.workerInitTimeoutMs ?? WORKER_INIT_TIMEOUT_MS;
    return new Promise((resolve, reject) => {
      this.ready = { resolve, reject };
      if (timeoutMs > 0) {
        this.readyTimer = setTimeout(() => {
          this.readyTimer = null;
          this.failAll(new Error("PCM fetch worker handshake timed out"));
        }, timeoutMs);
      }
      this.worker.postMessage({
        kind: "init",
        url: options.url,
        channelCount: options.channelCount,
        ...(options.sab ? { sab: options.sab } : {}),
      });
    });
  }

  setGeneration(generation: number): void {
    this.worker.postMessage({ kind: "generation", generation });
  }

  fetchRange(startFrame: number, endFrame: number): Promise<FetchedChunk> {
    const id = ++this.nextId;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.worker.postMessage({ kind: "fetch", id, startFrame, endFrame });
    });
  }

  acknowledgeFlush(generation: number, baseFrame: number): Promise<void> {
    return new Promise((resolve, reject) => {
      this.flush = { resolve, reject };
      this.worker.postMessage({ kind: "flush-ack", generation, baseFrame });
    });
  }

  private onMessage(data: unknown): void {
    const message = data as Record<string, unknown> | null;
    if (!message || typeof message !== "object") return;
    if (message.kind === "ready") {
      this.clearReadyTimer();
      this.ready?.resolve();
      this.ready = null;
      return;
    }
    if (message.kind === "flushed") {
      this.flush?.resolve();
      this.flush = null;
      return;
    }
    const id = message.id;
    if (typeof id !== "number") return;
    const pending = this.pending.get(id);
    if (!pending) return;
    this.pending.delete(id);
    if (message.ok === false) {
      pending.reject(
        message.kind === "stale"
          ? new StaleGenerationError()
          : new Error(
              typeof message.error === "string"
                ? message.error
                : "fetch failed",
            ),
      );
      return;
    }
    pending.resolve({
      startFrame: message.startFrame as number,
      frames: message.frames as number,
      ...(Array.isArray(message.channels)
        ? { channels: message.channels as Float32Array[] }
        : {}),
    });
  }

  stop(): void {
    this.worker.postMessage({ kind: "stop" });
  }

  dispose(): void {
    this.clearReadyTimer();
    this.worker.onmessage = null;
    this.worker.onerror = null;
    this.stop();
    this.worker.terminate();
    this.failAll(new Error("fetch source disposed"));
  }
}

/** Main-thread fallback: identical logic, no worker. */
export class DirectPcmSource implements PcmSource {
  readonly mode: PcmMode;
  readonly ring: SharedRing | null = null;
  private readonly fetcher: RangedPcmFetcher;

  constructor(options: PcmSourceOptions) {
    this.fetcher = new RangedPcmFetcher({
      url: options.url,
      channelCount: options.channelCount,
      ...(options.fetchBytes ? { fetchBytes: options.fetchBytes } : {}),
    });
    if (options.sab) {
      this.ring = this.fetcher.attachShared(options.sab);
      this.mode = "shared";
    } else {
      this.mode = "transfer";
    }
  }

  setGeneration(generation: number): void {
    this.fetcher.setGeneration(generation);
  }

  fetchRange(startFrame: number, endFrame: number): Promise<FetchedChunk> {
    return this.fetcher.fetchRange(startFrame, endFrame);
  }

  async acknowledgeFlush(generation: number, baseFrame: number): Promise<void> {
    this.fetcher.setGeneration(generation);
    if (this.ring) acknowledgeSharedFlush(this.ring, generation, baseFrame);
  }

  stop(): void {
    this.fetcher.abort();
  }

  dispose(): void {
    this.fetcher.abort();
  }
}

/**
 * Create the best available source. A worker is used when the runtime
 * provides one and the caller did not disable it; otherwise the direct
 * fallback runs the same code on the main thread.
 */
export async function createPcmSource(
  options: PcmSourceOptions,
): Promise<PcmSource> {
  const factory =
    options.workerFactory === undefined
      ? defaultWorkerFactory
      : options.workerFactory;
  const worker = factory ? factory() : null;
  if (worker) {
    try {
      return await WorkerPcmSource.create(
        worker,
        options,
        Boolean(options.sab),
      );
    } catch {
      try {
        worker.terminate();
      } catch {
        // Ignore termination failures during fallback.
      }
      return new DirectPcmSource(options);
    }
  }
  return new DirectPcmSource(options);
}
