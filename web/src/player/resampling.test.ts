// @vitest-environment node
/**
 * Hardware sample-rate adaptation tests (C2): verify that 44.1 kHz recordings
 * play at the exact original pitch, speed, and hardware wall-clock anchor time
 * on 48 kHz and 96 kHz CoreAudio/PipeWire/WASAPI outputs, and that 96 kHz
 * sources downsample cleanly to 48 kHz.
 */

import { describe, expect, it } from "vitest";
import { PlaybackCore, ResamplingCore } from "./mix-processor.js";

const QUANTUM = 128;

function makeSineCore(
  sourceRate: number,
  freqHz: number,
  seconds: number,
): PlaybackCore {
  const frames = Math.round(sourceRate * seconds);
  const left = new Float32Array(frames);
  const right = new Float32Array(frames);
  for (let i = 0; i < frames; i++) {
    const sample = 0.5 * Math.sin((2 * Math.PI * freqHz * i) / sourceRate);
    left[i] = sample;
    right[i] = sample;
  }
  const core = new PlaybackCore({
    sampleRate: sourceRate,
    frameCount: frames,
    sources: [{ channelCount: 2 }],
    capacityFrames: frames + 4096,
  });
  core.seek(0, 1, 0, null);
  core.enqueueChannels(0, [left, right]);
  core.resume();
  return core;
}

function measureFrequencyHz(samples: Float32Array, sampleRate: number): number {
  // Skip startup/tail edges and count positive-going zero crossings.
  const start = Math.floor(samples.length * 0.15);
  const end = Math.floor(samples.length * 0.85);
  const crossings: number[] = [];
  for (let i = start; i < end - 1; i++) {
    const a = samples[i];
    const b = samples[i + 1];
    if (a <= 0 && b > 0) {
      const frac = -a / (b - a);
      crossings.push(i + frac);
    }
  }
  expect(crossings.length).toBeGreaterThan(20);
  const span = crossings[crossings.length - 1] - crossings[0];
  const cycles = crossings.length - 1;
  return (cycles * sampleRate) / span;
}

describe("ResamplingCore hardware sample-rate adaptation", () => {
  it("bypasses when source and hardware sample rates match", () => {
    const core = makeSineCore(48_000, 440, 1);
    const adapter = new ResamplingCore(core, 48_000);
    expect(adapter.bypass).toBe(true);
    const out = [new Float32Array(QUANTUM), new Float32Array(QUANTUM)];
    const result = adapter.process(0, out);
    expect(result.consumed).toBe(QUANTUM);
  });

  it.each([
    { sourceRate: 44_100, outputRate: 48_000, label: "44.1 kHz -> 48 kHz" },
    { sourceRate: 44_100, outputRate: 96_000, label: "44.1 kHz -> 96 kHz" },
    { sourceRate: 96_000, outputRate: 48_000, label: "96 kHz -> 48 kHz" },
  ])(
    "preserves 440 Hz pitch and real-time anchor clock for $label",
    ({ sourceRate, outputRate }) => {
      const durationSec = 1.0;
      const core = makeSineCore(sourceRate, 440, 2.0);
      const adapter = new ResamplingCore(core, outputRate);
      expect(adapter.bypass).toBe(false);

      const totalOutFrames = Math.round(outputRate * durationSec);
      const rendered = new Float32Array(totalOutFrames);
      const block = [new Float32Array(QUANTUM), new Float32Array(QUANTUM)];
      let lastAnchor: { frame: number; time: number } | null = null;
      let offset = 0;

      while (offset < totalOutFrames) {
        const time = offset / outputRate;
        const result = adapter.process(time, block);
        if (result.anchor) {
          lastAnchor = {
            frame: result.anchor.frame,
            time: result.anchor.time,
          };
        }
        const copy = Math.min(QUANTUM, totalOutFrames - offset);
        rendered.set(block[0].subarray(0, copy), offset);
        offset += copy;
      }

      const measuredHz = measureFrequencyHz(rendered, outputRate);
      // Within 0.5 Hz (~2 cents) instead of the +8.84% (+38.9 Hz / +147 cents) bug.
      expect(Math.abs(measuredHz - 440)).toBeLessThan(0.5);

      // Anchor clock maps exact source frames to real hardware seconds.
      expect(lastAnchor).not.toBeNull();
      const sourceSeconds = lastAnchor!.frame / sourceRate;
      expect(Math.abs(sourceSeconds - lastAnchor!.time)).toBeLessThan(0.01);
    },
  );

  it("flushes pre-seek resampler history cleanly on reset()", () => {
    const core = makeSineCore(44_100, 440, 1.0);
    const adapter = new ResamplingCore(core, 48_000);
    const block = [new Float32Array(QUANTUM), new Float32Array(QUANTUM)];
    adapter.process(0, block);
    core.pause();
    core.seek(0, 2, 0, null);
    adapter.reset();
    const silent = [new Float32Array(QUANTUM), new Float32Array(QUANTUM)];
    adapter.process(0.5, silent);
    const maxAmp = silent[0].reduce(
      (peak, sample) => Math.max(peak, Math.abs(sample)),
      0,
    );
    expect(maxAmp).toBeLessThan(1e-5);
  });
});
