// @vitest-environment node
/**
 * StudioPlayer adapter tests (t9): load the mix + four stems as one aligned
 * group, map the engine states onto the UI seam, and drive the fixed
 * MixerController / PracticeController surfaces with a fake worklet.
 *
 * The real audio path is covered by the engine tests; here the fake node
 * lets us script anchors, underruns, ends and seeks deterministically.
 */

import { describe, expect, it } from "vitest";
import {
  createStudioPlayer,
  STEM_LABELS,
  studioPlayerOptionsFromProject,
  type StudioEngine,
} from "./studio-player";
import { applyRange, makeSourceBytes } from "./fetch-test-utils";
import type {
  AudioContextLike,
  TransportOptions,
  WorkletNodeLike,
} from "./transport";

const RATE = 48_000;
const FRAMES = 4 * RATE;
const DURATION = FRAMES / RATE;

type Message = Record<string, unknown>;

class FakeNode implements WorkletNodeLike {
  readonly posted: Message[] = [];
  readonly port: WorkletNodeLike["port"];
  connect(): void {}
  disconnect(): void {}
  constructor() {
    this.port = {
      postMessage: (message: unknown): void => {
        this.posted.push(message as Message);
      },
      onmessage: null,
    };
  }
  post(message: Message): void {
    this.port.onmessage?.({ data: message });
  }
  messagesOf(type: string): Message[] {
    return this.posted.filter((message) => message.type === type);
  }
  clear(): void {
    this.posted.length = 0;
  }
}

interface Rig {
  engine: StudioEngine;
  node: FakeNode;
  context: AudioContextLike & { currentTime: number };
  processorOptions: Record<string, unknown> | null;
}

function sourceBytes(value: number): ArrayBuffer {
  return makeSourceBytes([
    new Float32Array(FRAMES).fill(value),
    new Float32Array(FRAMES).fill(value),
  ]);
}

async function makeRig(
  options: {
    stems?: boolean;
    missingStems?: boolean;
    autoLoad?: boolean;
    grid?: { bpm: number; bpb: number; beatsSeconds: number[] };
  } = {},
): Promise<Rig> {
  const node = new FakeNode();
  const context = { currentTime: 0, sampleRate: RATE, destination: null };
  let processorOptions: Record<string, unknown> | null = null;
  const bytes = new Map<string, ArrayBuffer>([
    ["memory://mix", sourceBytes(0.05)],
  ]);
  for (const label of STEM_LABELS) {
    bytes.set(`memory://${label}`, sourceBytes(0.1));
  }
  const fetchBytes = async (
    url: string,
    startByte: number,
    endByte: number,
  ): Promise<ArrayBuffer> => {
    if (
      options.missingStems &&
      url.startsWith("memory://") &&
      url !== "memory://mix"
    ) {
      throw new Error("stem cache is missing");
    }
    const payload = bytes.get(url);
    if (!payload) throw new Error(`missing test source ${url}`);
    return applyRange(payload, startByte, endByte);
  };
  const transportOptions: TransportOptions = {
    contextFactory: () => context,
    workletFactory: (_context, opts) => {
      processorOptions = opts;
      return node;
    },
    fetchBytes,
    workerFactory: null,
    stretchBytes: new ArrayBuffer(8),
    prebufferFrames: 1024,
    lookaheadFrames: 2048,
    chunkFrames: 1024,
    preRollFrames: 0,
    capacityFrames: 4096,
  };
  const engine = createStudioPlayer({
    projectId: "project-1",
    sampleRate: RATE,
    channelCount: 2,
    frameCount: FRAMES,
    durationSeconds: DURATION,
    mixUrl: "memory://mix",
    stems:
      options.stems === false
        ? []
        : STEM_LABELS.map((label) => ({ id: label, url: `memory://${label}` })),
    grid: options.grid ?? { bpm: 120, bpb: 4, beatsSeconds: [] },
    transportOptions,
    ...(options.autoLoad === false ? { autoLoad: false } : {}),
  });
  if (options.autoLoad !== false) await engine.ready;
  return { engine, node, context, processorOptions };
}

async function finishSeek(node: FakeNode): Promise<void> {
  const seek = node.messagesOf("seek").at(-1);
  expect(seek).toBeDefined();
  node.post({ type: "flushed", generation: seek!.generation });
  await new Promise((resolve) => setTimeout(resolve, 0));
}

describe("live grid replacement", () => {
  it("updates metronome beats, accents and count-in without reloading", async () => {
    const { engine, node } = await makeRig();
    engine.practice.setCountInBars(1);
    engine.player.setLoopRange({ startSeconds: 0, endSeconds: 2 });
    engine.player.setLoopEnabled(true);
    engine.player.play();
    engine.player.pause();
    node.clear();

    engine.player.updateGrid?.({
      bpm: 90,
      bpb: 3,
      beatsSeconds: [0, 2 / 3, 4 / 3, 2],
      offsetSeconds: 0,
    });

    const metronome = node.messagesOf("metronome").at(-1);
    expect(metronome?.beats).toEqual([
      { frame: 0, strength: "downbeat" },
      { frame: 32000, strength: "beat" },
      { frame: 64000, strength: "beat" },
      { frame: 96000, strength: "downbeat" },
    ]);

    engine.player.play();
    const countIn = node.messagesOf("count-in").at(-1);
    expect(countIn).toMatchObject({
      bars: 1,
      beatsPerBar: 3,
      beatFrames: 32000,
    });
    engine.dispose();
  });

  it("keeps playback running across a grid replacement", async () => {
    const { engine } = await makeRig();
    engine.player.play();
    expect(engine.player.getState().status).toBe("playing");

    engine.updateGrid({ bpm: 100, bpb: 3, beatsSeconds: [0, 0.6, 1.2] });

    expect(engine.player.getState().status).toBe("playing");
    expect(engine.transport.state).toBe("playing");
    engine.dispose();
  });
});

describe("project loading and stem alignment", () => {
  it("loads the mix and four stems as one group", async () => {
    const { engine, processorOptions } = await makeRig();
    expect(engine.player.getState().status).toBe("paused");
    expect(engine.transport.sourceIds).toEqual(["mix", ...STEM_LABELS]);
    expect(processorOptions?.sources).toEqual(
      Array.from({ length: 5 }, () => ({ channelCount: 2 })),
    );
    // The canonical mix is muted by default so the same performance is not
    // heard twice; the four stems remain audible.
    const mixer = engine.mixer.getState();
    expect(mixer.mix.muted).toBe(true);
    for (const label of STEM_LABELS) {
      expect(mixer[label]).toEqual({
        gainDb: 0,
        pan: 0,
        muted: false,
        soloed: false,
      });
    }
    expect(engine.player.getState().durationSeconds).toBe(DURATION);
    engine.dispose();
  });

  it("falls back to the mix with a user-visible notice when stems are missing", async () => {
    const { engine } = await makeRig({ missingStems: true });
    expect(engine.player.getState().error).toBeNull();
    expect(engine.transport.sourceIds).toEqual(["mix"]);
    expect(engine.getNotice()).toContain("Stems unavailable");
    expect(engine.mixer.getState().mix.muted).toBe(false);
    expect(engine.player.getState().status).toBe("paused");
    engine.dispose();
  });

  it("plays the mix only for an analysis-free project", async () => {
    const { engine } = await makeRig({ stems: false });
    expect(engine.transport.sourceIds).toEqual(["mix"]);
    expect(engine.getNotice()).toBeNull();
    engine.dispose();
  });

  it("builds options from a project and keeps the four server labels", () => {
    const options = studioPlayerOptionsFromProject({
      id: "p1",
      durationSeconds: 10,
      asset: { sampleRate: 44_100, channels: 2 },
      stems: STEM_LABELS.map((label) => ({
        id: `stem-${label}`,
        role: label,
      })),
      grid: { bpm: 100, meter: { numerator: 3 } },
    });
    expect(options.stems?.map((stem) => stem.id)).toEqual([...STEM_LABELS]);
    expect(options.stems?.[0].url).toBe("/api/projects/p1/stems/drums/pcm");
    expect(options.grid).toMatchObject({ bpm: 100, bpb: 3 });
    expect(options.frameCount).toBe(441_000);
  });
});

describe("StudioPlayer state mapping", () => {
  it("maps the seven engine states and only ends after a natural end", async () => {
    const { engine, node } = await makeRig();
    const player = engine.player;
    expect(player.getState().status).toBe("paused");
    player.play();
    expect(player.getState().status).toBe("playing");
    node.post({ type: "ended", generation: 1 });
    expect(player.getState().status).toBe("ended");
    expect(player.getState().positionSeconds).toBe(DURATION);
    // A trailing anchor from the worklet must not rewind the visible end.
    node.post({ type: "anchor", frame: 0, time: 0, paused: true, generation: 1 });
    expect(player.getState().positionSeconds).toBe(DURATION);
    expect(player.getState().status).toBe("ended");
    player.pause();
    expect(player.getState().status).toBe("ended");

    // While playing, a seek keeps the Pause label: the user still intends
    // playback even though the engine briefly reports seeking/buffering.
    player.play();
    player.seek(1);
    expect(player.getState().status).toBe("loading");
    expect(player.getState().intendedPlaying).toBe(true);
    await finishSeek(node);
    expect(player.getState().status).toBe("playing");
    expect(player.getState().intendedPlaying).toBe(true);
    player.pause();
    expect(player.getState().status).toBe("paused");

    // A manual seek to the end is not EOF: while seeking it is loading, and
    // once settled it stays paused rather than ended.
    player.seek(DURATION);
    expect(player.getState().status).toBe("loading");
    await finishSeek(node);
    expect(player.getState().status).toBe("paused");
    expect(player.getState().positionSeconds).toBe(DURATION);
    engine.dispose();
  });

  it("does not end an infinite loop while paused mid-loop", async () => {
    const { engine, node } = await makeRig();
    engine.player.setLoopRange({ startSeconds: 1, endSeconds: 2 });
    engine.practice.setLoopEnabled(true);
    await finishSeek(node);
    engine.player.play();
    node.post({
      type: "anchor",
      frame: 90_000,
      time: 1,
      rate: 1,
      paused: true,
    });
    engine.player.pause();
    expect(engine.player.getState().status).toBe("paused");
    expect(engine.player.getState().loopEnabled).toBe(true);
    engine.dispose();
  });

  it("maps speed, loop seconds and duration onto the engine", async () => {
    const { engine, node } = await makeRig();
    engine.player.setSpeed(1.5);
    expect(engine.practice.getState().speed).toBe(1.5);
    expect(engine.transport.speed).toBe(1.5);

    engine.player.setLoopRange({ startSeconds: 1, endSeconds: 2 });
    engine.player.setLoopEnabled(true);
    await finishSeek(node);
    expect(engine.transport.loop).toMatchObject({
      startFrame: RATE,
      endFrame: 2 * RATE,
    });
    expect(engine.player.getState().loopRange).toEqual({
      startSeconds: 1,
      endSeconds: 2,
    });

    engine.player.setDuration(99);
    expect(engine.player.getState().durationSeconds).toBe(DURATION);
    engine.dispose();
  });

  it("seeks and reports a position within 30 ms of the audio anchor", async () => {
    const { engine, node, context } = await makeRig();
    engine.player.play();
    engine.player.seek(1);
    await finishSeek(node);
    node.post({
      type: "anchor",
      frame: 48_000,
      time: 1,
      rate: 1,
      paused: false,
    });
    context.currentTime = 1.01;
    expect(
      Math.abs(engine.player.getState().positionSeconds - 1.01),
    ).toBeLessThanOrEqual(0.03);
    engine.dispose();
  });

  it("changes speed while playing without resetting the position", async () => {
    const { engine, node, context } = await makeRig();
    engine.player.play();
    node.post({
      type: "anchor",
      frame: 96_000,
      time: 1,
      rate: 1,
      paused: false,
    });
    context.currentTime = 1;
    const before = engine.player.getState().positionSeconds;
    const seeksBefore = node.messagesOf("seek").length;
    engine.player.setSpeed(1.5);
    expect(node.messagesOf("seek").length).toBe(seeksBefore);
    node.post({
      type: "anchor",
      frame: 99_600,
      time: 1.05,
      rate: 1.5,
      paused: false,
    });
    context.currentTime = 1.1;
    // The adapter refreshes at the UI tick (50 ms); the anchor itself is
    // exact, so one tick is enough to observe the extrapolated position.
    await new Promise((resolve) => setTimeout(resolve, 120));
    const after = engine.player.getState().positionSeconds;
    expect(after).toBeGreaterThan(before);
    // 0.05 s × 1.5× = 0.075 s of source after the 2.075 s anchor.
    expect(after).toBeCloseTo(2.15, 3);
    engine.dispose();
  });
});

describe("MixerController", () => {
  it("applies gain, pan, mute and solo without a seek", async () => {
    const { engine, node } = await makeRig();
    const seeksBefore = node.messagesOf("seek").length;
    engine.mixer.setGain("bass", -6);
    engine.mixer.setPan("bass", 0.5);
    engine.mixer.setMuted("drums", true);
    engine.mixer.setSoloed("vocals", true);
    const state = engine.mixer.getState();
    expect(state.bass.gainDb).toBe(-6);
    expect(state.bass.pan).toBe(0.5);
    expect(state.drums.muted).toBe(true);
    expect(state.vocals.soloed).toBe(true);
    expect(node.messagesOf("seek").length).toBe(seeksBefore);
    const params = node.messagesOf("params");
    const bass = params.filter((message) => message.source === 2).at(-1);
    expect(bass).toMatchObject({ balance: 0.5, mute: false, solo: false });
    expect(bass?.gain).toBeCloseTo(Math.pow(10, -6 / 20), 6);
    expect(
      params.filter((message) => message.source === 1).at(-1),
    ).toMatchObject({
      mute: true,
    });
    expect(
      params.filter((message) => message.source === 4).at(-1),
    ).toMatchObject({
      solo: true,
    });
    engine.dispose();
  });

  it("keeps a stable snapshot and notifies subscribers", async () => {
    const { engine } = await makeRig();
    const seen: string[] = [];
    const unsubscribe = engine.mixer.subscribe((state) => {
      seen.push(Object.keys(state).join(","));
    });
    const first = engine.mixer.getState();
    expect(engine.mixer.getState()).toBe(first);
    engine.mixer.setMuted("bass", true);
    expect(seen.length).toBeGreaterThan(1);
    unsubscribe();
    engine.dispose();
  });
});

describe("PracticeController", () => {
  it("maps tempo, count-in and metronome beats with the bar accent", async () => {
    const { engine, node } = await makeRig();
    engine.practice.setCountInBars(1);
    engine.practice.setMetronomeEnabled(true);
    engine.practice.setMetronomeVolume(0.7);
    const metronome = node.messagesOf("metronome").at(-1);
    expect(metronome).toMatchObject({ volume: 0.7 });
    const beats = metronome?.beats as Array<{
      frame: number;
      strength: string;
    }>;
    expect(beats.length).toBeGreaterThan(4);
    expect(beats[0].strength).toBe("downbeat");
    expect(beats[1].strength).toBe("beat");
    expect(beats[4].strength).toBe("downbeat");

    engine.practice.setAccentDownbeat(false);
    const flat = node.messagesOf("metronome").at(-1)?.beats as Array<{
      strength: string;
    }>;
    expect(flat.every((beat) => beat.strength === "beat")).toBe(true);
    engine.dispose();
  });

  it("starts a count-in before the first loop pass", async () => {
    const { engine, node } = await makeRig();
    engine.player.setLoopRange({ startSeconds: 0, endSeconds: 2 });
    engine.practice.setLoopEnabled(true);
    await finishSeek(node);
    engine.practice.setCountInBars(1);
    node.clear();
    engine.player.play();
    expect(node.messagesOf("count-in").at(0)).toMatchObject({
      bars: 1,
      beatsPerBar: 4,
      beatFrames: 24_000,
    });
    const types = node.posted.map((message) => message.type);
    expect(types.indexOf("count-in")).toBeLessThan(types.indexOf("resume"));
    engine.dispose();
  });
});

describe("diagnostics and notices", () => {
  it("reports underruns and a user-visible rebuffering notice", async () => {
    const { engine, node } = await makeRig();
    engine.player.play();
    node.post({ type: "underrun", generation: 1 });
    expect(engine.player.getState().status).toBe("loading");
    expect(engine.getNotice()).toBe("Buffering audio…");
    expect(engine.diagnostics().underruns).toBe(1);
    node.post({ type: "buffered", frames: 4096, generation: 1 });
    expect(engine.player.getState().status).toBe("playing");
    engine.dispose();
  });

  it("reports bounded decoder latency and source ids", async () => {
    const { engine, node } = await makeRig();
    node.post({
      type: "stretch-ready",
      inputLatency: 2880,
      outputLatency: 2880,
    });
    const diagnostics = engine.diagnostics();
    expect(diagnostics.latencySeconds).toBeCloseTo((2880 * 2) / RATE, 6);
    expect(diagnostics.sourceIds).toEqual(["mix", ...STEM_LABELS]);
    expect(diagnostics.capacityFrames).toBe(4096);
    engine.dispose();
  });
});

describe("count-in independence (t37)", () => {
  it("counts in with a detected grid, metronome off and no loop", async () => {
    const { engine, node } = await makeRig({
      stems: false,
      grid: { bpm: 100, bpb: 3, beatsSeconds: [] },
    });
    engine.practice.setCountInBars(1);
    node.clear();
    engine.player.play();
    expect(node.messagesOf("count-in").at(0)).toMatchObject({
      bars: 1,
      beatsPerBar: 3,
      beatFrames: 28_800,
    });
    expect(engine.transport.loop).toBeNull();
    expect(engine.practice.getState().metronomeEnabled).toBe(false);
    engine.dispose();
  });
});

describe("mono source with stereo stems (H2)", () => {
  it("preserves per-stem channelCount and frameCount and fetches 8-byte stereo ranges", async () => {
    const monoFrames = 4096;
    const options = studioPlayerOptionsFromProject(
      {
        id: "mono-project",
        durationSeconds: monoFrames / RATE,
        asset: {
          sampleRate: RATE,
          channels: 1,
        },
        stems: [
          {
            id: "bass",
            role: "bass",
            channels: 2,
            frames: monoFrames,
          },
        ],
        grid: null,
      },
      { frameCount: monoFrames },
    );

    expect(options.channelCount).toBe(1);
    expect(options.stems).toEqual([
      {
        id: "bass",
        url: "/api/projects/mono-project/stems/bass/pcm",
        channelCount: 2,
        frameCount: monoFrames,
      },
    ]);

    const monoBytes = makeSourceBytes([new Float32Array(monoFrames).fill(0.2)]);
    const stereoBytes = makeSourceBytes([
      new Float32Array(monoFrames).fill(0.1),
      new Float32Array(monoFrames).fill(-0.1),
    ]);
    const requestedRanges: Array<{ url: string; start: number; end: number }> =
      [];
    const node = new FakeNode();
    const engine = createStudioPlayer({
      ...options,
      transportOptions: {
        contextFactory: () => ({
          currentTime: 0,
          sampleRate: RATE,
          destination: null,
        }),
        workletFactory: () => node,
        fetchBytes: async (url, start, end) => {
          requestedRanges.push({ url, start, end });
          return applyRange(
            url.includes("/stems/") ? stereoBytes : monoBytes,
            start,
            end,
          );
        },
        workerFactory: null,
        stretchBytes: new ArrayBuffer(8),
        prebufferFrames: 1024,
        lookaheadFrames: 2048,
        chunkFrames: 1024,
        preRollFrames: 0,
        capacityFrames: 4096,
      },
    });
    await engine.ready;
    const mixReq = requestedRanges.find((r) => !r.url.includes("/stems/"));
    const stemReq = requestedRanges.find((r) => r.url.includes("/stems/"));
    expect(mixReq).toBeDefined();
    expect(stemReq).toBeDefined();
    // 1024 frames * 4 bytes = 4096 bytes for mono mix; 1024 * 8 = 8192 bytes for stereo stem.
    expect(mixReq!.end - mixReq!.start + 1).toBe(1024 * 4);
    expect(stemReq!.end - stemReq!.start + 1).toBe(1024 * 8);
    expect(stemReq!.start % 8).toBe(0);
    expect((stemReq!.end + 1) % 8).toBe(0);
    engine.dispose();
  });

  it("appends stemCacheKey to stem PCM URLs when missing (P1-1)", () => {
    const options = studioPlayerOptionsFromProject({
      id: "p1",
      durationSeconds: 10,
      asset: { sampleRate: 48_000, channels: 2 },
      stemCacheKey: "cache-v2",
      stems: [
        {
          id: "stem-bass",
          role: "bass",
          audioUrl: "/api/projects/p1/stems/bass/pcm",
        },
        {
          id: "stem-drums",
          role: "drums",
          audioUrl: "/api/projects/p1/stems/drums/pcm?v=explicit-v1",
        },
      ],
      grid: null,
    });
    expect(options.stems?.[0].url).toBe(
      "/api/projects/p1/stems/bass/pcm?v=cache-v2",
    );
    expect(options.stems?.[1].url).toBe(
      "/api/projects/p1/stems/drums/pcm?v=explicit-v1",
    );
  });

  it("surfaces audio output change notice through StudioPlayer and clears on play (P2-2)", async () => {
    const listeners = new Set<() => void>();
    const context: AudioContextLike = {
      currentTime: 0,
      sampleRate: RATE,
      state: "running",
      destination: null,
      resume: () => {
        context.state = "running";
        return Promise.resolve();
      },
      addEventListener: (_type: string, listener: () => void) => {
        listeners.add(listener);
      },
      removeEventListener: (_type: string, listener: () => void) => {
        listeners.delete(listener);
      },
    };
    const mixBytes = makeSourceBytes([
      new Float32Array(FRAMES).fill(0.1),
      new Float32Array(FRAMES).fill(-0.1),
    ]);
    const node = new FakeNode();
    const engine = createStudioPlayer({
      projectId: "p1",
      mixUrl: "memory://mix",
      sampleRate: RATE,
      channelCount: 2,
      frameCount: FRAMES,
      transportOptions: {
        contextFactory: () => context,
        workletFactory: () => node,
        fetchBytes: async (_url, start, end) => applyRange(mixBytes, start, end),
        workerFactory: null,
        stretchBytes: new ArrayBuffer(8),
        prebufferFrames: 1024,
        lookaheadFrames: 2048,
        chunkFrames: 1024,
        preRollFrames: 0,
        capacityFrames: 4096,
      },
    });
    await engine.ready;
    engine.player.play();
    expect(engine.getNotice()).toBeNull();

    context.state = "interrupted";
    for (const listener of listeners) listener();
    expect(engine.player.getState().status).toBe("paused");
    expect(engine.getNotice()).toContain("Audio output changed");

    engine.player.play();
    expect(engine.getNotice()).toBeNull();
    engine.dispose();
  });
});
