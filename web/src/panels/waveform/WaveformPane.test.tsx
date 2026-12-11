import "@testing-library/jest-dom/vitest";

import { useState } from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { Selection } from "./selection";
import {
  clampViewport,
  fitViewport,
  visibleEndSeconds,
  zoomViewport,
  type Viewport,
} from "./viewport";
import { WaveformPane, type WaveformPaneProps } from "./WaveformPane";
import { makePeaksBuffer } from "./peaksFixture";

const WIDTH = 960;
const HEIGHT = 96;
const DURATION = 8;
const FIT = fitViewport(DURATION, WIDTH);

const LANE = {
  id: "mix",
  name: "Mix",
  peaks: makePeaksBuffer({
    buckets: 64,
    sampleRate: 8000,
    samplesPerBucket: 1000,
  }),
};

function setup(overrides: Partial<WaveformPaneProps> = {}) {
  const onViewportChange = vi.fn();
  const onSelectionChange = vi.fn();
  const onSeek = vi.fn();
  const onTogglePlay = vi.fn();
  const onToggleFollow = vi.fn();
  const props: WaveformPaneProps = {
    lane: LANE,
    viewport: FIT,
    durationSeconds: DURATION,
    selection: null,
    positionSeconds: 0,
    playing: false,
    follow: false,
    widthPx: WIDTH,
    heightPx: HEIGHT,
    onViewportChange,
    onSelectionChange,
    onSeek,
    onTogglePlay,
    onToggleFollow,
    ...overrides,
  };
  render(<WaveformPane {...props} />);
  return {
    onViewportChange,
    onSelectionChange,
    onSeek,
    onTogglePlay,
    onToggleFollow,
    pane: screen.getByTestId("waveform-mix"),
  };
}

describe("WaveformPane rendering", () => {
  it("draws an SVG path from the peaks binary and names the lane", () => {
    setup();

    expect(screen.getByText("Mix")).toBeInTheDocument();
    const path = screen.getByTestId("waveform-path-mix").getAttribute("d");
    expect(path).toBeTruthy();
    expect(path?.startsWith("M")).toBe(true);
    expect(path).not.toContain("NaN");
  });

  it("says so when the peaks binary is unusable", () => {
    setup({ lane: { ...LANE, peaks: new ArrayBuffer(3) } });

    expect(screen.getByText("Waveform unavailable")).toBeInTheDocument();
  });

  it("marks the selected region and the playhead", () => {
    setup({
      selection: { startSeconds: 2, endSeconds: 4 },
      positionSeconds: 3,
    });

    expect(screen.getByTestId("waveform-selection-mix")).toBeInTheDocument();
    const playhead = screen.getByTestId("waveform-playhead-mix");
    expect(playhead).toBeInTheDocument();
  });
});

describe("WaveformPane keyboard shortcuts", () => {
  it("toggles playback with space", () => {
    const { pane, onTogglePlay } = setup();

    fireEvent.keyDown(pane, { key: " " });

    expect(onTogglePlay).toHaveBeenCalledTimes(1);
  });

  it("zooms in, out and back to fit", () => {
    const { pane, onViewportChange } = setup();

    fireEvent.keyDown(pane, { key: "+" });
    const zoomed = onViewportChange.mock.calls[0][0] as Viewport;
    expect(zoomed.secondsPerPixel).toBeLessThan(FIT.secondsPerPixel);

    onViewportChange.mockClear();
    fireEvent.keyDown(pane, { key: "-" });
    expect(
      (onViewportChange.mock.calls[0][0] as Viewport).secondsPerPixel,
    ).toBeCloseTo(FIT.secondsPerPixel);

    onViewportChange.mockClear();
    fireEvent.keyDown(pane, { key: "0" });
    expect(onViewportChange).toHaveBeenCalledWith(FIT);
  });

  it("zooms out from a zoomed viewport", () => {
    const zoomed = zoomViewport(FIT, DURATION, WIDTH, 4, 0);
    const { pane, onViewportChange } = setup({ viewport: zoomed });

    fireEvent.keyDown(pane, { key: "-" });

    const next = onViewportChange.mock.calls[0][0] as Viewport;
    expect(next.secondsPerPixel).toBeGreaterThan(zoomed.secondsPerPixel);
    expect(next.secondsPerPixel).toBeLessThanOrEqual(FIT.secondsPerPixel);
  });

  it("zooms to the selection with z", () => {
    const { pane, onViewportChange } = setup({
      selection: { startSeconds: 2, endSeconds: 4 },
    });

    fireEvent.keyDown(pane, { key: "z" });

    const viewport = onViewportChange.mock.calls[0][0] as Viewport;
    expect(viewport.secondsPerPixel).toBeLessThan(DURATION / WIDTH);
    expect(viewport.startSeconds).toBeLessThanOrEqual(2);
  });

  it("toggles follow with f and seeks with the arrows", () => {
    const { pane, onSeek, onToggleFollow } = setup({ positionSeconds: 3 });

    fireEvent.keyDown(pane, { key: "f" });
    expect(onToggleFollow).toHaveBeenCalledTimes(1);

    fireEvent.keyDown(pane, { key: "ArrowRight" });
    expect(onSeek).toHaveBeenCalledWith(4);

    fireEvent.keyDown(pane, { key: "ArrowLeft", shiftKey: true });
    expect(onSeek).toHaveBeenCalledWith(0);
  });
});

describe("WaveformPane selection drag", () => {
  it("selects a dragged region and clamps it to the track", () => {
    const { pane, onSelectionChange } = setup();

    fireEvent.mouseDown(pane, { clientX: 120, button: 0 });
    fireEvent.mouseMove(pane, { clientX: 360 });
    fireEvent.mouseUp(pane, { clientX: 360 });

    const calls = onSelectionChange.mock.calls.map(
      (call) => call[0] as Selection,
    );
    expect(calls[calls.length - 1].startSeconds).toBeCloseTo(1);
    expect(calls[calls.length - 1].endSeconds).toBeCloseTo(3);
  });

  it("seeks on a click without a drag", () => {
    const { pane, onSelectionChange, onSeek } = setup();

    fireEvent.mouseDown(pane, { clientX: 480, button: 0 });
    fireEvent.mouseUp(pane, { clientX: 480 });

    expect(onSeek).toHaveBeenCalledWith(4);
    expect(onSelectionChange).toHaveBeenLastCalledWith(null);
  });
});

describe("WaveformPane scrolling and wheel zoom", () => {
  it("scrolls the viewport with the wheel", () => {
    const zoomed = zoomViewport(FIT, DURATION, WIDTH, 4, 0);
    const { pane, onViewportChange } = setup({ viewport: zoomed });

    fireEvent.wheel(pane, { deltaY: 100 });

    const scrolled = onViewportChange.mock.calls[0][0] as Viewport;
    expect(scrolled.startSeconds).toBeGreaterThan(zoomed.startSeconds);
  });

  it("zooms around the pointer with ctrl+wheel", () => {
    const { pane, onViewportChange } = setup();

    fireEvent.wheel(pane, { deltaY: -100, ctrlKey: true, clientX: 480 });

    const zoomed = onViewportChange.mock.calls[0][0] as Viewport;
    expect(zoomed.secondsPerPixel).toBeLessThan(FIT.secondsPerPixel);
  });

  it("ignores zero-delta pinch events and scales trackpad pinch smoothly", () => {
    const zoomed = zoomViewport(FIT, DURATION, WIDTH, 4, 0);
    const { pane, onViewportChange } = setup({ viewport: zoomed });

    fireEvent.wheel(pane, { deltaY: 0, ctrlKey: true, clientX: 480 });
    expect(onViewportChange).not.toHaveBeenCalled();

    fireEvent.wheel(pane, { deltaY: -1.5, ctrlKey: true, clientX: 480 });
    expect(onViewportChange).toHaveBeenCalledTimes(1);
    const next = onViewportChange.mock.calls[0][0] as Viewport;
    const ratio = zoomed.secondsPerPixel / next.secondsPerPixel;
    expect(ratio).toBeGreaterThan(1.0);
    expect(ratio).toBeLessThan(1.02);
  });
});

describe("WaveformPane follow", () => {
  it("pages the viewport when the playhead reaches the right page line", () => {
    const zoomed = zoomViewport(FIT, DURATION, WIDTH, 4, 0);
    const { onViewportChange } = setup({
      viewport: zoomed,
      playing: true,
      follow: true,
      positionSeconds: 6,
    });

    const followed = onViewportChange.mock.calls[0][0] as Viewport;
    expect(followed.startSeconds).toBeGreaterThan(zoomed.startSeconds);
    expect(
      followed.startSeconds <= 6 && 6 <= visibleEndSeconds(followed, WIDTH),
    ).toBe(true);
  });

  it("does not scroll while the playhead is before the page line", () => {
    const zoomed = zoomViewport(FIT, DURATION, WIDTH, 4, 0);
    const { onViewportChange } = setup({
      viewport: zoomed,
      playing: true,
      follow: true,
      positionSeconds: 1,
    });

    expect(onViewportChange).not.toHaveBeenCalled();
  });

  it("does not auto-scroll when follow is disabled", () => {
    const zoomed = zoomViewport(FIT, DURATION, WIDTH, 4, 0);
    const { onViewportChange } = setup({
      viewport: zoomed,
      playing: true,
      follow: false,
      positionSeconds: 6,
    });

    expect(onViewportChange).not.toHaveBeenCalled();
  });

  it("pages back when playback loops to the start", () => {
    const zoomed = zoomViewport(FIT, DURATION, WIDTH, 4, 0);
    const scrolled = clampViewport(
      { startSeconds: 30, secondsPerPixel: zoomed.secondsPerPixel },
      DURATION,
      WIDTH,
    );
    const { onViewportChange } = setup({
      viewport: scrolled,
      playing: true,
      follow: true,
      positionSeconds: 0,
    });

    expect((onViewportChange.mock.calls[0][0] as Viewport).startSeconds).toBe(
      0,
    );
  });

  it("prevents Safari gesturestart/gesturechange native zoom and zooms smoothly (M5)", () => {
    const { pane, onViewportChange } = setup();
    const startEvent = new Event("gesturestart", { cancelable: true });
    Object.defineProperty(startEvent, "scale", { value: 1 });
    pane.dispatchEvent(startEvent);
    expect(startEvent.defaultPrevented).toBe(true);

    const changeEvent = new Event("gesturechange", { cancelable: true });
    Object.defineProperty(changeEvent, "scale", { value: 1.2 });
    Object.defineProperty(changeEvent, "clientX", { value: 480 });
    pane.dispatchEvent(changeEvent);
    expect(changeEvent.defaultPrevented).toBe(true);
    expect(onViewportChange).toHaveBeenCalledTimes(1);
    const next = onViewportChange.mock.calls[0][0] as Viewport;
    expect(next.secondsPerPixel).toBeLessThan(FIT.secondsPerPixel);

    const endEvent = new Event("gestureend", { cancelable: true });
    pane.dispatchEvent(endEvent);
    expect(endEvent.defaultPrevented).toBe(true);
  });

  it("tracks Safari gesture scale incrementally across viewport re-renders and deduplicates wheel pinch (F1)", () => {
    const history: Viewport[] = [];
    function StatefulHarness() {
      const [viewport, setViewport] = useState<Viewport>(FIT);
      return (
        <WaveformPane
          lane={LANE}
          viewport={viewport}
          durationSeconds={DURATION}
          selection={null}
          positionSeconds={0}
          playing={false}
          follow={false}
          widthPx={WIDTH}
          heightPx={HEIGHT}
          onViewportChange={(next) => {
            history.push(next);
            setViewport(next);
          }}
          onSelectionChange={vi.fn()}
          onSeek={vi.fn()}
          onTogglePlay={vi.fn()}
          onToggleFollow={vi.fn()}
        />
      );
    }

    render(<StatefulHarness />);
    const pane = screen.getByTestId("waveform-mix");

    const start = new Event("gesturestart", { cancelable: true });
    Object.defineProperty(start, "scale", { value: 1 });
    act(() => {
      pane.dispatchEvent(start);
    });

    for (const scale of [1.1, 1.25, 1.5]) {
      const ev = new Event("gesturechange", { cancelable: true });
      Object.defineProperty(ev, "scale", { value: scale });
      Object.defineProperty(ev, "clientX", { value: 480 });
      act(() => {
        pane.dispatchEvent(ev);
      });
    }
    const atPeak = history[history.length - 1];
    // Total zoom ratio across 1.0 -> 1.1 -> 1.25 -> 1.5 must be ~1.5x, not runaway 2.06x.
    expect(FIT.secondsPerPixel / atPeak.secondsPerPixel).toBeCloseTo(1.5, 2);

    // Reversing scale (1.5 -> 1.4) must zoom OUT rather than zooming further in.
    const reverse = new Event("gesturechange", { cancelable: true });
    Object.defineProperty(reverse, "scale", { value: 1.4 });
    Object.defineProperty(reverse, "clientX", { value: 480 });
    act(() => {
      pane.dispatchEvent(reverse);
    });
    const afterReverse = history[history.length - 1];
    expect(afterReverse.secondsPerPixel).toBeGreaterThan(
      atPeak.secondsPerPixel,
    );
    expect(FIT.secondsPerPixel / afterReverse.secondsPerPixel).toBeCloseTo(
      1.4,
      2,
    );

    act(() => {
      pane.dispatchEvent(new Event("gestureend", { cancelable: true }));
    });

    // A ctrl+wheel pinch triggers a re-render; an immediate Safari gesturechange must stay deduplicated.
    const beforeWheel = history.length;
    fireEvent.wheel(pane, { deltaY: -10, ctrlKey: true, clientX: 480 });
    expect(history.length).toBe(beforeWheel + 1);
    const dup = new Event("gesturechange", { cancelable: true });
    Object.defineProperty(dup, "scale", { value: 1.2 });
    Object.defineProperty(dup, "clientX", { value: 480 });
    act(() => {
      pane.dispatchEvent(dup);
    });
    expect(history.length).toBe(beforeWheel + 1);
  });
});
