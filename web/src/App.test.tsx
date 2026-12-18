import "@testing-library/jest-dom/vitest";

import { act } from "react";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { AnalysisJobClient } from "./state/analysis";
import type {
  SeparationJobClient,
  SeparationJobState,
} from "./state/separation";
import { createFakeMixer } from "./state/fakeMixer";
import { createFakePlayer } from "./state/fakePlayer";
import { createFakePractice } from "./state/fakePractice";
import {
  createFakeSetupClient,
  incompleteSetupStatus,
  readySetupStatus,
  staleEnvironmentSetupStatus,
} from "./state/fakeSetup";
import type { SetupClient } from "./state/setup";
import { makePeaksBuffer } from "./panels/waveform/peaksFixture";
import {
  defaultSeparationModels,
  HTDEMUCS_MODEL,
} from "./state/separationModels";
import type { SeparationModel, SeparationModelsResponse } from "./api/types";
import {
  parseStudioProject,
  type ShellApi,
  type ServerPracticeState,
  type StudioProject,
} from "./state/project";
import {
  createShellTransport,
  type StudioRuntime,
} from "./state/studioRuntime";
import { App } from "./App";

// The shell falls back to measuring the window in jsdom; 1300 px leaves
// the same 940 px stage the fixed-width tests used for pointer coordinates.
Object.defineProperty(window, "innerWidth", {
  configurable: true,
  writable: true,
  value: 1300,
});

const BEATS = Array.from({ length: 16 }, (_, index) => index * 0.5);

function payload(options: { analysis?: boolean; stems?: boolean } = {}) {
  const analysis = options.analysis ?? true;
  const stems = options.stems ?? true;
  return {
    id: "p1",
    name: "Demo take",
    revision: 2,
    title: "Demo take",
    durationSeconds: 8,
    duration_seconds: 8,
    asset: {
      id: "a1",
      sampleRate: 44100,
      sample_rate: 44100,
      channels: 1,
      frames: 352800,
    },
    grid: analysis
      ? {
          bpm: 120,
          bpb: 4,
          meter: { numerator: 4, denominator: 4 },
          offsetSeconds: 0,
          beats: BEATS,
          bars: [0, 2, 4, 6],
        }
      : null,
    key: analysis ? "C major" : null,
    stems: stems
      ? ["drums", "bass", "other", "vocals"].map((label) => ({
          label,
          url: `/api/projects/p1/stems/${label}/pcm`,
          frames: 352800,
          channels: 1,
          sampleRate: 44100,
        }))
      : [],
    document: analysis
      ? {
          grid: {
            bpm: 120,
            bpb: 4,
            meter: { numerator: 4, denominator: 4 },
            offsetSeconds: 0,
            beats: BEATS,
            bars: [0, 2, 4, 6],
          },
          key: "C major",
          chords: [
            { start_seconds: 0, end_seconds: 2, label: "C:maj" },
            { start_seconds: 2, end_seconds: 4, label: "A:min7" },
            { start_seconds: 4, end_seconds: 5, label: "N" },
          ],
          analysis: { bpb: 4, bpm: 120, key: "C major", cached: true },
        }
      : {},
  };
}

const PROJECT = parseStudioProject(payload());
const PROJECT_WITHOUT_STEMS = parseStudioProject(payload({ stems: false }));
const PROJECT_WITHOUT_ANALYSIS = parseStudioProject(
  payload({ analysis: false }),
);

const SCNET_MODEL: SeparationModel = {
  ...HTDEMUCS_MODEL,
  id: "scnet-xl-ihf",
  name: "SCNet XL IHF",
  engine: "msst",
  default: false,
  bundled: false,
  installed: false,
  status: "missing",
  size_bytes: 214069684,
  install_command: "make models-install ID=scnet-xl-ihf",
  labels: ["drums", "bass", "other", "vocals"],
  metrics: {
    device: "cpu",
    fixture_seconds: 8,
    wall_seconds: 58.2,
    child_seconds: 55.32,
  },
};

const BS_ROFORMER_MODEL: SeparationModel = {
  ...SCNET_MODEL,
  id: "bs-roformer-sw",
  name: "BS-RoFormer-SW",
  installed: true,
  status: "installed",
  size_bytes: 699416765,
  install_command: "make models-install ID=bs-roformer-sw",
  labels: ["bass", "drums", "other", "vocals", "guitar", "piano"],
  metrics: {
    device: "cpu",
    fixture_seconds: 8,
    wall_seconds: 67.35,
    child_seconds: 65.97,
  },
};

const MODEL_RESPONSE: SeparationModelsResponse = {
  default: "htdemucs_ft",
  models: [HTDEMUCS_MODEL, SCNET_MODEL, BS_ROFORMER_MODEL],
};

function sixStemProject(stemModel: string | null = "bs-roformer-sw") {
  const raw = payload({ stems: false });
  const labels = ["piano", "vocals", "guitar", "bass", "other", "drums"];
  return parseStudioProject({
    ...raw,
    stems: labels.map((label) => ({
      label,
      url: `/api/projects/p1/stems/${label}/pcm`,
      frames: 352800,
      channels: 1,
      sampleRate: 44100,
      model: stemModel,
    })),
    document: {
      ...raw.document,
      stemModel,
    },
  });
}

interface Rig {
  player: ReturnType<typeof createFakePlayer>;
  mixer: ReturnType<typeof createFakeMixer>;
  practice: ReturnType<typeof createFakePractice>;
  runtime: StudioRuntime;
}

function makeRig(project: StudioProject, notice: string | null = null): Rig {
  const ids = ["mix", ...project.stems.map((stem) => stem.id)];
  const player = createFakePlayer({ durationSeconds: project.durationSeconds });
  const mixer = createFakeMixer(ids);
  const practice = createFakePractice();
  return {
    player,
    mixer,
    practice,
    runtime: {
      player,
      mixer,
      practice,
      ready: Promise.resolve(),
      getNotice: () => notice,
      subscribeNotice(listener) {
        listener(notice);
        return () => {};
      },
      dispose: vi.fn(),
    },
  };
}

function makeApi(
  project: StudioProject,
  options: {
    failOpen?: boolean;
    analysis?: StudioProject;
  } = {},
): ShellApi & { calls: string[]; saved: ServerPracticeState[] } {
  const calls: string[] = [];
  const saved: ServerPracticeState[] = [];
  let revision = project.revision;
  return {
    calls,
    saved,
    async listLibrary() {
      calls.push("listLibrary");
      return [
        {
          id: "p1",
          title: "Demo take",
          durationSeconds: 8,
          sampleRate: 44100,
          channels: 1,
          importedAt: "2026-10-31T18:00:00Z",
          projectId: "p1",
        },
      ];
    },
    async openProject(projectId) {
      calls.push(`open:${projectId}`);
      if (options.failOpen) {
        throw new Error("server exploded");
      }
      return options.analysis ?? project;
    },
    async importRecording() {
      calls.push("import");
      const entry = await this.listLibrary();
      return entry[0];
    },
    async fetchPeaks(assetId) {
      calls.push(`peaks:${assetId}`);
      return makePeaksBuffer({
        buckets: 64,
        sampleRate: 8000,
        samplesPerBucket: 1000,
      });
    },
    async fetchStemPeaks(projectId, label) {
      calls.push(`stemPeaks:${projectId}:${label}`);
      return makePeaksBuffer({
        buckets: 64,
        sampleRate: 8000,
        samplesPerBucket: 1000,
      });
    },
    async fetchSeparationModels() {
      calls.push("separationModels");
      return defaultSeparationModels();
    },
    async saveState(projectId, state) {
      calls.push(`save:${projectId}:${state.sections.length}`);
      saved.push(state);
      revision += 1;
      return revision;
    },
  };
}

function analysisClient(): AnalysisJobClient {
  return {
    start: vi.fn(async () => ({
      id: "job-1",
      status: "running" as const,
      progress: 0.5,
      message: "chords",
      error: null,
      snapshot: null,
    })),
    status: vi.fn(async () => ({
      id: "job-1",
      status: "succeeded" as const,
      progress: 1,
      message: "done",
      error: null,
      snapshot: null,
    })),
  };
}

function setup(
  options: {
    project?: StudioProject;
    api?: ShellApi;
    failOpen?: boolean;
    notice?: string | null;
    autosaveDelayMs?: number;
    setupClient?: SetupClient;
    separationClient?: SeparationJobClient;
  } = {},
) {
  const project = options.project ?? PROJECT;
  const api = (options.api ??
    makeApi(project, { failOpen: options.failOpen })) as ShellApi & {
    calls: string[];
    saved: ServerPracticeState[];
  };
  const rig = makeRig(project, options.notice ?? null);
  const transport = createShellTransport(() => rig.runtime);
  const client = analysisClient();
  const view = render(
    <App
      api={api}
      transport={transport}
      analysisClient={client}
      separationClient={options.separationClient}
      setupClient={options.setupClient ?? createFakeSetupClient()}
      createPcmLoader={() => async (startFrame: number, endFrame: number) => ({
        samples: new Float32Array(2048),
        sampleRate: 44100,
        channels: 1,
        startFrame,
        frames: endFrame - startFrame,
      })}
      autosaveDelayMs={options.autosaveDelayMs ?? 0}
    />,
  );
  return { api, rig, client, view, project };
}

function mockMeasuredWidth(element: HTMLElement, width: number): void {
  Object.defineProperty(element, "getBoundingClientRect", {
    configurable: true,
    value: () => ({
      width,
      height: 0,
      left: 0,
      right: width,
      top: 0,
      bottom: 0,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    }),
  });
}

function pointerEvent(element: Element, type: string, clientX: number): void {
  fireEvent(
    element,
    new MouseEvent(type, {
      bubbles: true,
      cancelable: true,
      clientX,
      button: 0,
    }),
  );
}

function precedes(first: Element, second: Element): boolean {
  return (
    (first.compareDocumentPosition(second) &
      Node.DOCUMENT_POSITION_FOLLOWING) !==
    0
  );
}

async function openProject() {
  await screen.findByRole("button", { name: "Open Demo take" });
  await userEvent.click(screen.getByRole("button", { name: "Open Demo take" }));
  await waitFor(() =>
    expect(screen.getByTestId("status-line")).toHaveTextContent(
      "Loaded Demo take",
    ),
  );
}

function chooseModel(modelId = "htdemucs_ft"): void {
  fireEvent.change(screen.getByLabelText("Separation model"), {
    target: { value: modelId },
  });
}

function separationJob(
  status: SeparationJobState["status"],
  progress: number,
  overrides: Partial<SeparationJobState> = {},
): SeparationJobState {
  return {
    id: "sep-1",
    status,
    progress,
    message: status,
    error: null,
    stems: null,
    ...overrides,
  };
}

interface SeparationServer {
  client: SeparationJobClient & {
    start: ReturnType<typeof vi.fn>;
    status: ReturnType<typeof vi.fn>;
    cancel: ReturnType<typeof vi.fn>;
  };
  resolveStatus: (state: SeparationJobState) => void;
}

function separationServer(
  options: { states?: SeparationJobState[]; deferred?: boolean } = {},
): SeparationServer {
  const queue = [...(options.states ?? [])];
  let resolveStatus: (state: SeparationJobState) => void = () => {};
  const start = vi.fn(async () => separationJob("running", 0.1));
  const status = vi.fn(() => {
    if (options.deferred) {
      return new Promise<SeparationJobState>((resolve) => {
        resolveStatus = resolve;
      });
    }
    return Promise.resolve(queue.shift() ?? separationJob("succeeded", 1));
  });
  const cancel = vi.fn(async () =>
    separationJob("cancelled", 0, { message: "cancelled" }),
  );
  return {
    client: { start, status, cancel },
    resolveStatus: (state) => resolveStatus(state),
  };
}

function separationApp(options: {
  initial: StudioProject;
  refreshed?: StudioProject;
  client: SeparationJobClient;
  models?: SeparationModelsResponse;
}) {
  const api = makeApi(options.initial);
  if (options.models !== undefined) {
    api.fetchSeparationModels = async () =>
      options.models as SeparationModelsResponse;
  }
  const projects = [options.initial, options.refreshed ?? options.initial];
  let opens = 0;
  api.openProject = async (projectId: string) => {
    api.calls.push(`open:${projectId}`);
    const project = projects[Math.min(opens, projects.length - 1)];
    opens += 1;
    return project;
  };
  const rigs: Rig[] = [];
  const transport = createShellTransport((): StudioRuntime => {
    const rig = makeRig(projects[Math.min(rigs.length, projects.length - 1)]);
    rigs.push(rig);
    return rig.runtime;
  });
  const analysis = analysisClient();
  render(
    <App
      api={api}
      transport={transport}
      analysisClient={analysis}
      separationClient={options.client}
      setupClient={createFakeSetupClient()}
      separationPollIntervalMs={1}
      createPcmLoader={() => async (startFrame: number, endFrame: number) => ({
        samples: new Float32Array(2048),
        sampleRate: 44100,
        channels: 1,
        startFrame,
        frames: endFrame - startFrame,
      })}
      autosaveDelayMs={0}
    />,
  );
  return { api, rigs, analysis };
}

describe("App integration", () => {
  it("shows the setup wizard before the library, skips and reopens it", async () => {
    const setupFake = createFakeSetupClient(incompleteSetupStatus());
    setup({ setupClient: setupFake });

    expect(await screen.findByTestId("setup-wizard")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Open Demo take" }),
    ).not.toBeInTheDocument();
    expect(screen.getByTestId("setup-checks")).not.toHaveTextContent("ffmpeg");
    expect(screen.getByTestId("setup-media-tools")).toHaveTextContent("ffmpeg");
    expect(setupFake.calls).toContain("status");

    fireEvent.click(screen.getByTestId("setup-skip"));
    expect(
      await screen.findByRole("button", { name: "Open Demo take" }),
    ).toBeInTheDocument();
    expect(setupFake.calls).toContain("skip:true");

    fireEvent.click(screen.getByRole("button", { name: "Setup" }));
    expect(await screen.findByTestId("setup-wizard")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("setup-close"));
    expect(
      await screen.findByRole("button", { name: "Open Demo take" }),
    ).toBeInTheDocument();
  });

  it("opens setup when the installed environment needs a repair", async () => {
    const setupFake = createFakeSetupClient(staleEnvironmentSetupStatus());
    setup({ setupClient: setupFake });

    expect(await screen.findByTestId("setup-wizard")).toBeInTheDocument();
    expect(screen.getByTestId("setup-environments")).toHaveTextContent(
      "Repair needed",
    );
    expect(setupFake.calls).toContain("status");
  });

  it("gates analysis, separation and import when setup is incomplete", async () => {
    const skipped = incompleteSetupStatus();
    skipped.skipped = true;
    const setupFake = createFakeSetupClient(skipped);
    setup({ setupClient: setupFake, project: PROJECT_WITHOUT_STEMS });
    await openProject();

    expect(screen.getByLabelText("Run analysis")).toBeDisabled();
    expect(screen.getByLabelText("Import recording")).toBeDisabled();
    expect(screen.getByLabelText("Separation model")).toHaveValue("");
    expect(
      screen.getByRole("button", { name: "Separate stems" }),
    ).toBeDisabled();
    expect(screen.getByTestId("analysis-setup")).toHaveTextContent(/FFmpeg/);
    expect(screen.getByTestId("library-setup")).toHaveTextContent(/FFmpeg/);
    expect(screen.getByTestId("separation-setup")).toHaveTextContent(
      /Open setup/,
    );

    fireEvent.click(
      screen.getByRole("button", { name: "Open setup from analysis" }),
    );
    expect(await screen.findByTestId("setup-wizard")).toBeInTheDocument();
  });

  it("gates import and analysis when only media tools are missing", async () => {
    const missingMedia = readySetupStatus({
      mediaTools: {
        ffmpeg: { installed: false, path: "/tools/ffmpeg/ffmpeg" },
        ffprobe: { installed: false, path: "/tools/ffmpeg/ffprobe" },
      },
      mediaToolsReady: false,
      readiness: {
        ...readySetupStatus().readiness,
        media_tools_ready: false,
      },
    });
    setup({
      project: PROJECT_WITHOUT_STEMS,
      setupClient: createFakeSetupClient(missingMedia),
    });
    await openProject();

    expect(screen.getByLabelText("Run analysis")).toBeDisabled();
    expect(screen.getByLabelText("Import recording")).toBeDisabled();
    expect(screen.getByTestId("analysis-setup")).toHaveTextContent(/FFmpeg/);
    expect(screen.getByTestId("library-setup")).toHaveTextContent(/FFmpeg/);
    expect(
      screen.getByRole("button", { name: "Separate stems" }),
    ).toBeDisabled();
  });

  it("never selects a separation model implicitly for a fresh project", async () => {
    setup({ project: PROJECT_WITHOUT_STEMS });
    await openProject();

    expect(screen.getByLabelText("Separation model")).toHaveValue("");
    expect(
      screen.getByRole("button", { name: "Separate stems" }),
    ).toBeDisabled();
    expect(
      screen.getByText("Choose a model before separating."),
    ).toBeInTheDocument();
  });

  it("refreshes models after setup install and enables Separate with the id", async () => {
    let installed = false;
    let phase: "setup" | "ready" = "setup";
    const setupFake = createFakeSetupClient(incompleteSetupStatus());
    setupFake.status = vi.fn(async () =>
      phase === "ready" ? readySetupStatus() : incompleteSetupStatus(),
    );
    setupFake.startModels = vi.fn(async () => {
      installed = true;
      phase = "ready";
      return separationJob("queued", 0, { id: "setup-models" });
    });
    setupFake.job = vi.fn(async () =>
      separationJob("succeeded", 1, { id: "setup-models" }),
    );
    const api = makeApi(PROJECT_WITHOUT_STEMS);
    let modelFetches = 0;
    api.fetchSeparationModels = async () => {
      modelFetches += 1;
      return {
        default: null,
        models: [
          {
            ...HTDEMUCS_MODEL,
            installed,
            status: installed ? ("installed" as const) : ("missing" as const),
          },
        ],
      };
    };
    const separation: SeparationJobClient & {
      start: ReturnType<typeof vi.fn>;
    } = {
      start: vi.fn(async () =>
        separationJob("failed", 0, {
          id: "sep-failed",
          error: "stop",
        }),
      ),
      status: vi.fn(async () => separationJob("failed", 0)),
      cancel: vi.fn(async () => separationJob("cancelled", 0)),
    };
    setup({
      api,
      project: PROJECT_WITHOUT_STEMS,
      setupClient: setupFake,
      separationClient: separation,
    });

    await screen.findByTestId("setup-wizard");
    expect(modelFetches).toBe(1);
    const card = screen.getByTestId("setup-model-card-htdemucs_ft");
    fireEvent.click(within(card).getByLabelText("Select Demucs htdemucs_ft"));
    fireEvent.click(
      within(card).getByLabelText("Accept Demucs htdemucs_ft licence"),
    );
    fireEvent.click(screen.getByTestId("setup-model-install"));

    await waitFor(() =>
      expect(screen.queryByTestId("setup-wizard")).not.toBeInTheDocument(),
    );
    await waitFor(() => expect(modelFetches).toBeGreaterThanOrEqual(2));
    await openProject();
    const select = (await screen.findByLabelText(
      "Separation model",
    )) as HTMLSelectElement;
    expect(
      Array.from(select.options).find(
        (option) => option.value === "htdemucs_ft",
      )?.disabled,
    ).toBe(false);
    fireEvent.change(select, { target: { value: "htdemucs_ft" } });
    expect(
      screen.getByRole("button", { name: "Separate stems" }),
    ).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: "Separate stems" }));
    await waitFor(() =>
      expect(separation.start).toHaveBeenCalledWith("p1", "htdemucs_ft"),
    );
  });

  it("refreshes models when setup is skipped, keeping the placeholder only without models", async () => {
    let installed = false;
    const setupFake = createFakeSetupClient(incompleteSetupStatus());
    const api = makeApi(PROJECT_WITHOUT_STEMS);
    let modelFetches = 0;
    api.fetchSeparationModels = async () => {
      modelFetches += 1;
      return {
        default: null,
        models: [
          {
            ...HTDEMUCS_MODEL,
            installed,
            status: installed ? ("installed" as const) : ("missing" as const),
          },
        ],
      };
    };
    setup({
      api,
      project: PROJECT_WITHOUT_STEMS,
      setupClient: setupFake,
    });

    await screen.findByTestId("setup-wizard");
    expect(modelFetches).toBe(1);
    installed = true;
    fireEvent.click(screen.getByTestId("setup-skip"));
    expect(
      await screen.findByRole("button", { name: "Open Demo take" }),
    ).toBeInTheDocument();
    await waitFor(() => expect(modelFetches).toBeGreaterThanOrEqual(2));
    await openProject();
    const select = screen.getByLabelText(
      "Separation model",
    ) as HTMLSelectElement;
    expect(
      Array.from(select.options).find(
        (option) => option.value === "htdemucs_ft",
      )?.disabled,
    ).toBe(false);
  });

  it("keeps the Choose a model placeholder when setup installed nothing", async () => {
    const api = makeApi(PROJECT_WITHOUT_STEMS);
    api.fetchSeparationModels = async () => ({
      default: null,
      models: [
        {
          ...HTDEMUCS_MODEL,
          installed: false,
          status: "missing" as const,
        },
      ],
    });
    setup({ api, project: PROJECT_WITHOUT_STEMS });
    await openProject();

    const select = screen.getByLabelText(
      "Separation model",
    ) as HTMLSelectElement;
    expect(select.value).toBe("");
    expect(
      Array.from(select.options).find(
        (option) => option.value === "htdemucs_ft",
      )?.disabled,
    ).toBe(true);
    expect(
      screen.getByRole("button", { name: "Separate stems" }),
    ).toBeDisabled();
  });

  it("mounts the chord ribbon, sections, mixer, practice, analysis and spectrogram", async () => {
    setup();
    await openProject();

    expect(screen.getByTestId("chord-ribbon")).toBeInTheDocument();
    expect(screen.getByTestId("section-lane")).toBeInTheDocument();
    expect(screen.getByTestId("mixer")).toBeInTheDocument();
    expect(screen.getByTestId("practice")).toBeInTheDocument();
    expect(screen.getByTestId("analysis")).toBeInTheDocument();
    expect(screen.getByTestId("spectrogram")).toBeInTheDocument();
    expect(screen.getByTestId("waveform-a1")).toBeInTheDocument();

    const mixer = within(screen.getByTestId("mixer"));
    expect(mixer.getByText("Bass")).toBeInTheDocument();
    expect(mixer.getByText("Drums")).toBeInTheDocument();
    expect(screen.getByTestId("waveform-vocals")).toBeInTheDocument();
    expect(screen.getByTestId("chord-block-0")).toHaveTextContent("C");
    expect(screen.getByTestId("analysis-cache-badge")).toHaveTextContent(
      "Cached",
    );
    expect(screen.getByRole("button", { name: "Play" })).toBeInTheDocument();
    expect(screen.getByTestId("transport-status")).not.toHaveTextContent(
      "Playing",
    );
  });

  it("has no header and swaps track metadata and drawer readouts", async () => {
    setup();
    await openProject();

    expect(
      screen.queryByRole("heading", { name: "Bass practice studio" }),
    ).not.toBeInTheDocument();
    const toolbar = screen
      .getByTestId("stage-measure")
      .parentElement?.querySelector(".stage-toolbar");
    expect(toolbar).not.toBeNull();
    expect(
      within(toolbar as HTMLElement).getByTestId("project-title"),
    ).toHaveTextContent("Demo take");
    expect(
      within(toolbar as HTMLElement).getByTestId("key-readout"),
    ).toHaveTextContent("C major");
    expect(
      within(toolbar as HTMLElement).getByTestId("bpm-readout"),
    ).toHaveTextContent("120 · 4/4");
    const transport = screen.getByRole("region", { name: "Transport" });
    expect(
      within(transport).getByTestId("transport-position"),
    ).toBeInTheDocument();
    expect(
      within(transport).getByTestId("transport-bar-beat"),
    ).toBeInTheDocument();
    expect(transport.querySelector('select[aria-label="Speed"]')).toBeNull();
    expect(screen.getByLabelText("Practice speed")).toBeInTheDocument();
    expect(screen.getByTestId("status-line")).toBeInTheDocument();
    expect(screen.getByTestId("save-status")).toBeInTheDocument();
  });

  it("orders Analysis, Mixer and Library in the rail and keeps Practice in the bottom bar", async () => {
    setup();
    await openProject();

    const rail = screen.getByTestId("studio-rail");
    const children = Array.from(rail.children).map((element) => {
      if (element.classList.contains("library")) return "library";
      return element.getAttribute("data-testid");
    });
    expect(children).toEqual(["analysis", "mixer", "library"]);
    expect(within(rail).getByTestId("analysis")).toBeInTheDocument();
    expect(within(rail).getByTestId("mixer")).toBeInTheDocument();
    expect(within(rail).queryByTestId("practice")).not.toBeInTheDocument();
    expect(rail.querySelector(".library")).not.toBeNull();
    expect(document.querySelector(".studio-column")).toBeNull();
    expect(document.querySelector(".studio-main > .stage")).not.toBeNull();
    const practice = screen.getByTestId("practice");
    expect(practice).toBeInTheDocument();
    expect(
      within(practice).getByLabelText("Practice speed"),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Beats per bar")).toBeInTheDocument();
    expect(screen.queryByLabelText("Pitch")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Snap mode")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Accent downbeat" }),
    ).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Metronome volume")).not.toBeInTheDocument();

    const transport = screen.getByRole("region", { name: "Transport" });
    expect(
      within(transport).getByTestId("transport-practice-zone"),
    ).toContainElement(practice);
    const center = within(transport).getByTestId("transport-center");
    const buttons = within(center).getAllByRole("button");
    expect(buttons.map((button) => button.getAttribute("aria-label"))).toEqual([
      "Return to start",
      "Play",
      "Loop",
    ]);
    expect(within(transport).getByTestId("transport-status")).toHaveClass(
      "visually-hidden",
    );
    expect(
      within(transport).getByTestId("transport-position"),
    ).toBeInTheDocument();
    expect(
      within(transport).getByTestId("transport-bar-beat"),
    ).toBeInTheDocument();
    expect(
      within(transport).queryByTestId("project-title"),
    ).not.toBeInTheDocument();
    const toolbar = screen
      .getByTestId("stage-measure")
      .parentElement?.querySelector(".stage-toolbar");
    expect(toolbar).not.toBeNull();
    expect(
      within(toolbar as HTMLElement).getByTestId("project-title"),
    ).toBeInTheDocument();
    expect(
      within(toolbar as HTMLElement).getByTestId("key-readout"),
    ).toBeInTheDocument();
    expect(
      within(toolbar as HTMLElement).getByTestId("bpm-readout"),
    ).toBeInTheDocument();
    expect(
      within(toolbar as HTMLElement).queryByTestId("transport-position"),
    ).not.toBeInTheDocument();
  });

  it("orders the stage zoom buttons minus then plus", async () => {
    setup();
    await openProject();

    const toolbar = screen
      .getByTestId("stage-measure")
      .parentElement?.querySelector(".stage-toolbar");
    expect(toolbar).not.toBeNull();
    const buttons = within(toolbar as HTMLElement).getAllByRole("button");
    expect(buttons[0]).toHaveAccessibleName("Zoom out");
    expect(buttons[0]).toHaveTextContent("−");
    expect(buttons[1]).toHaveAccessibleName("Zoom in");
    expect(buttons[1]).toHaveTextContent("+");
    expect(
      screen.getByRole("button", { name: "Zoom to selection" }),
    ).toBeEnabled();
  });

  it("zooms to eight bars around the playhead when nothing is selected", async () => {
    const base = payload();
    const longer = parseStudioProject({
      ...base,
      durationSeconds: 60,
      duration_seconds: 60,
      asset: { ...base.asset, frames: 60 * 44100 },
    });
    setup({ project: longer });
    await openProject();

    const zoom = screen.getByRole("button", { name: "Zoom to selection" });
    expect(zoom).toBeEnabled();
    expect(screen.getByTestId("status-detail")).toHaveTextContent("zoom 100%");

    fireEvent.click(zoom);

    expect(screen.getByTestId("status-detail")).toHaveTextContent("zoom 750%");
  });

  it("uses one measured full-stage width and reflows the panes on resize", async () => {
    const { rig } = setup();
    await openProject();
    const measure = screen.getByTestId("stage-measure") as HTMLElement;

    function paneWidths(): string[] {
      const timeline = screen
        .getByTestId("section-lane")
        .querySelector(".section-timeline") as HTMLElement;
      const waveform = screen
        .getByTestId("waveform-a1")
        .querySelector("svg") as SVGSVGElement;
      const stemWidths = ["vocals", "drums", "bass", "other"].map((label) => {
        const svg = screen
          .getByTestId(`waveform-${label}`)
          .querySelector("svg") as SVGSVGElement;
        return `${svg.getAttribute("width")}px`;
      });
      return [
        screen.getByTestId("time-ruler").style.width,
        `${waveform.getAttribute("width")}px`,
        screen.getByTestId("spectrogram").style.width,
        screen.getByTestId("chord-ribbon").style.width,
        timeline.style.width,
        ...stemWidths,
      ];
    }

    expect(new Set(paneWidths())).toEqual(new Set(["940px"]));

    mockMeasuredWidth(measure, 1234);
    fireEvent(window, new Event("resize"));
    await waitFor(() =>
      expect(screen.getByTestId("time-ruler").style.width).toBe("1234px"),
    );
    expect(new Set(paneWidths())).toEqual(new Set(["1234px"]));

    fireEvent.click(screen.getByTestId("time-ruler"), { clientX: 617 });
    await waitFor(() =>
      expect(rig.player.getState().positionSeconds).toBeCloseTo(4, 1),
    );
    const rulerLeft = Number.parseFloat(
      screen.getByTestId("ruler-playhead").style.left,
    );
    const waveformX = Number(
      screen.getByTestId("waveform-playhead-a1").getAttribute("x1"),
    );
    expect(waveformX).toBeCloseTo(rulerLeft, 1);
    expect(waveformX).toBeCloseTo(617, 1);

    mockMeasuredWidth(measure, 720);
    fireEvent(window, new Event("resize"));
    await waitFor(() =>
      expect(screen.getByTestId("time-ruler").style.width).toBe("720px"),
    );
    expect(new Set(paneWidths())).toEqual(new Set(["720px"]));
    expect(
      Number.parseFloat(screen.getByTestId("ruler-playhead").style.left),
    ).toBeCloseTo(360, 1);
    expect(
      Number(screen.getByTestId("waveform-playhead-a1").getAttribute("x1")),
    ).toBeCloseTo(360, 1);
  });

  it("still zooms exactly to an existing selection", async () => {
    const base = payload();
    const longer = parseStudioProject({
      ...base,
      durationSeconds: 60,
      duration_seconds: 60,
      asset: { ...base.asset, frames: 60 * 44100 },
    });
    setup({ project: longer });
    await openProject();

    const pane = screen.getByTestId("waveform-a1");
    fireEvent.mouseDown(pane, { clientX: 235, button: 0 });
    fireEvent.mouseMove(pane, { clientX: 470 });
    fireEvent.mouseUp(pane, { clientX: 470 });

    fireEvent.click(screen.getByRole("button", { name: "Zoom to selection" }));

    expect(screen.getByTestId("status-detail")).toHaveTextContent("zoom 345%");
  });

  it("aligns ruler, chord, section and waveform playheads at fit and zoom", async () => {
    setup();
    await openProject();

    function playheadXs(): number[] {
      const ruler = parseFloat(screen.getByTestId("ruler-playhead").style.left);
      const chord = parseFloat(
        screen.getByTestId("chord-ribbon-playhead").style.left,
      );
      const section = parseFloat(
        screen.getByTestId("section-playhead").style.left,
      );
      const waveform = Number(
        screen.getByTestId("waveform-playhead-a1").getAttribute("x1"),
      );
      return [ruler, chord, section, waveform];
    }

    async function checkPositions(positions: number[]): Promise<number> {
      let previous: number | null = null;
      for (const x of positions) {
        fireEvent.click(screen.getByTestId("time-ruler"), { clientX: x });
        if (previous !== null) {
          await waitFor(() =>
            expect(playheadXs()[0]).not.toBeCloseTo(previous as number),
          );
        }
        const xs = playheadXs();
        expect(new Set(xs).size).toBe(1);
        previous = xs[0];
      }
      return previous as number;
    }

    const fitX = await checkPositions([100, 470, 800]);

    fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    const zoomX = await checkPositions([100, 470, 800]);
    expect(zoomX).not.toBe(fitX);
  });

  it("computes guide x from the pane origin, not the stage border box", async () => {
    setup();
    await openProject();
    const stage = screen.getByRole("region", { name: "Waveform stage" });
    const ruler = screen.getByTestId("time-ruler");
    vi.spyOn(ruler, "getBoundingClientRect").mockReturnValue({
      x: 100,
      y: 0,
      left: 100,
      top: 0,
      right: 1040,
      bottom: 58,
      width: 940,
      height: 58,
      toJSON: () => ({}),
    } as DOMRect);
    const pending: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
      pending.push(callback);
      return 1;
    });
    vi.stubGlobal("cancelAnimationFrame", () => undefined);

    const event = new Event("pointermove", { bubbles: true });
    Object.defineProperties(event, {
      clientX: { value: 200 },
      pointerType: { value: "mouse" },
    });
    fireEvent(ruler, event);
    pending[0](0);

    expect(stage.style.getPropertyValue("--hover-x")).toBe("100px");
    expect(stage).toHaveAttribute("data-hover-time", "0.851");
    vi.unstubAllGlobals();
  });

  it("tracks a shared hover guide with rAF throttling and no side effects", async () => {
    const { api, rig } = setup();
    await openProject();
    const stage = screen.getByRole("region", { name: "Waveform stage" });
    const pending: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
      pending.push(callback);
      return pending.length;
    });
    vi.stubGlobal("cancelAnimationFrame", () => undefined);

    function pointerMove(
      element: Element,
      clientX: number,
      pointerType: string,
    ): void {
      const event = new Event("pointermove", { bubbles: true });
      Object.defineProperties(event, {
        clientX: { value: clientX },
        pointerType: { value: pointerType },
      });
      fireEvent(element, event);
    }

    function flushFrames(): void {
      const callbacks = pending.splice(0);
      for (const callback of callbacks) {
        callback(0);
      }
    }

    const callsBefore = [...rig.player.calls];
    const apiCallsBefore = [...api.calls];
    const ruler = screen.getByTestId("time-ruler");
    pointerMove(ruler, 200, "mouse");
    pointerMove(ruler, 400, "mouse");
    pointerMove(ruler, 470, "mouse");

    expect(pending).toHaveLength(1);
    expect(stage).not.toHaveAttribute("data-hovering");
    flushFrames();
    expect(stage).toHaveAttribute("data-hovering", "true");
    expect(stage.style.getPropertyValue("--hover-x")).toBe("470px");
    expect(stage).toHaveAttribute("data-hover-time", "4.000");
    expect(screen.getAllByTestId("timeline-hover-guide")).toHaveLength(9);
    for (const guide of screen.getAllByTestId("timeline-hover-guide")) {
      expect(guide).not.toHaveAttribute("style");
    }
    expect(rig.player.calls).toEqual(callsBefore);
    expect(api.calls).toEqual(apiCallsBefore);

    fireEvent.pointerLeave(stage);
    expect(stage).not.toHaveAttribute("data-hovering");

    pointerMove(ruler, 250, "touch");
    flushFrames();
    expect(stage).not.toHaveAttribute("data-hovering");

    for (const target of [
      ruler,
      screen.getByTestId("waveform-a1"),
      screen.getByTestId("waveform-vocals"),
      document.querySelector(".chord-track") as Element,
      document.querySelector(".section-timeline") as Element,
      document.querySelector(".spectrogram-body") as Element,
    ]) {
      pointerMove(target, 300, "mouse");
      expect(pending).toHaveLength(1);
      flushFrames();
      expect(stage).toHaveAttribute("data-hovering", "true");
      fireEvent.pointerLeave(stage);
    }

    pointerMove(ruler, 300, "mouse");
    flushFrames();
    expect(stage).toHaveAttribute("data-hovering", "true");
    fireEvent(window, new Event("blur"));
    expect(stage).not.toHaveAttribute("data-hovering");
    vi.unstubAllGlobals();
  });

  it("shows the horizontal scrollbar only when zoomed and drags the shared view", async () => {
    setup();
    await openProject();

    expect(screen.queryByTestId("timeline-scrollbar")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    const scrollbar = await screen.findByTestId("timeline-scrollbar");
    const thumb = screen.getByTestId("timeline-scrollbar-thumb");
    const wideThumb = Number.parseFloat(thumb.style.width);
    expect(wideThumb).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    await waitFor(() =>
      expect(
        Number.parseFloat(
          screen.getByTestId("timeline-scrollbar-thumb").style.width,
        ),
      ).toBeLessThan(wideThumb),
    );

    const before = Number(scrollbar.getAttribute("aria-valuenow"));
    pointerEvent(thumb, "pointerdown", 300);
    pointerEvent(thumb.parentElement as Element, "pointermove", 420);
    await waitFor(() =>
      expect(
        Number(
          screen
            .getByTestId("timeline-scrollbar")
            .getAttribute("aria-valuenow"),
        ),
      ).toBeGreaterThan(before),
    );
    pointerEvent(thumb.parentElement as Element, "pointerup", 420);
  });

  it("pages while following and stops auto-scrolling when follow is off", async () => {
    const { rig } = setup();
    await openProject();
    fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    const scrollbar = await screen.findByTestId("timeline-scrollbar");
    const before = Number(scrollbar.getAttribute("aria-valuenow"));

    act(() => rig.player.setState({ status: "playing", positionSeconds: 7.5 }));
    await waitFor(() =>
      expect(
        Number(
          screen
            .getByTestId("timeline-scrollbar")
            .getAttribute("aria-valuenow"),
        ),
      ).toBeGreaterThan(before),
    );

    const follow = screen.getByRole("button", { name: "Follow playhead" });
    fireEvent.click(follow);
    expect(follow).toHaveAttribute("aria-pressed", "false");
    const stoppedAt = Number(
      screen.getByTestId("timeline-scrollbar").getAttribute("aria-valuenow"),
    );
    act(() => rig.player.setState({ status: "playing", positionSeconds: 0 }));
    await act(async () => undefined);
    expect(
      Number(
        screen.getByTestId("timeline-scrollbar").getAttribute("aria-valuenow"),
      ),
    ).toBe(stoppedAt);
  });

  it("orders mix, stem slot, chords, sections and spectrogram with the mixer left", async () => {
    const { api } = setup();
    await openProject();

    const mix = screen.getByTestId("waveform-a1");
    const stemSlot = screen.getByTestId("stem-lanes");
    const spectrogram = screen.getByTestId("spectrogram");
    const chords = screen.getByTestId("chord-ribbon");
    const sections = screen.getByTestId("section-lane");

    expect(precedes(mix, stemSlot)).toBe(true);
    expect(precedes(stemSlot, chords)).toBe(true);
    expect(precedes(chords, sections)).toBe(true);
    expect(precedes(sections, spectrogram)).toBe(true);

    expect(stemSlot).toHaveAttribute("data-stem-count", "4");
    expect(stemSlot).toHaveAttribute(
      "data-stem-ids",
      "vocals,drums,bass,other",
    );
    const stemPanes = Array.from(
      stemSlot.querySelectorAll(".waveform-pane"),
    ).map((pane) => pane.getAttribute("data-testid"));
    expect(stemPanes).toEqual([
      "waveform-vocals",
      "waveform-drums",
      "waveform-bass",
      "waveform-other",
    ]);
    expect(screen.getByTestId("waveform-vocals")).toHaveAttribute(
      "aria-label",
      "Vocals waveform pane",
    );
    expect(api.calls.filter((call) => call.startsWith("stemPeaks:"))).toEqual([
      "stemPeaks:p1:vocals",
      "stemPeaks:p1:drums",
      "stemPeaks:p1:bass",
      "stemPeaks:p1:other",
    ]);

    fireEvent.click(screen.getByTestId("time-ruler"), { clientX: 470 });
    await waitFor(() =>
      expect(screen.getByTestId("transport-position")).toHaveTextContent(
        "0:04.0",
      ),
    );
    const mixPlayhead = Number(
      screen.getByTestId("waveform-playhead-a1").getAttribute("x1"),
    );
    const rulerPlayhead = Number.parseFloat(
      screen.getByTestId("ruler-playhead").style.left,
    );
    expect(rulerPlayhead).toBeCloseTo(mixPlayhead, 0);
    for (const label of ["vocals", "drums", "bass", "other"]) {
      const x = Number(
        screen.getByTestId(`waveform-playhead-${label}`).getAttribute("x1"),
      );
      expect(Math.abs(x - mixPlayhead)).toBeLessThanOrEqual(1);
    }

    const zoomBefore = screen.getByTestId("status-detail").textContent;
    fireEvent.wheel(screen.getByTestId("waveform-vocals"), {
      deltaY: -120,
      ctrlKey: true,
      clientX: 100,
    });
    await waitFor(() =>
      expect(screen.getByTestId("status-detail")).not.toHaveTextContent(
        zoomBefore ?? "",
      ),
    );
    const zoomedMix = Number(
      screen.getByTestId("waveform-playhead-a1").getAttribute("x1"),
    );
    for (const label of ["vocals", "drums", "bass", "other"]) {
      const x = Number(
        screen.getByTestId(`waveform-playhead-${label}`).getAttribute("x1"),
      );
      expect(Math.abs(x - zoomedMix)).toBeLessThanOrEqual(1);
    }

    const rail = screen.getByTestId("studio-rail");
    const mixer = within(rail).getByTestId("mixer");
    expect(mixer).toBeInTheDocument();
    expect(rail.querySelector(".library")).not.toBeNull();
    expect(screen.getByTestId("stage-measure").contains(mixer)).toBe(false);
  });

  it("shows the analysed key, tempo and chord ribbon", async () => {
    setup();
    await openProject();

    expect(screen.getByTestId("key-readout")).toHaveTextContent("C major");
    expect(screen.getByTestId("bpm-readout")).toHaveTextContent("120 · 4/4");
    expect(screen.getByText("Am7")).toBeInTheDocument();
    expect(screen.getByText("N.C.")).toBeInTheDocument();
  });

  it("keeps transport shortcuts, ruler seeking and follow working", async () => {
    const { rig } = setup();
    await openProject();
    const pane = screen.getByTestId("waveform-a1");

    fireEvent.keyDown(pane, { key: " " });
    expect(rig.player.calls).toContain("toggle");

    fireEvent.click(screen.getByTestId("time-ruler"), { clientX: 470 });
    expect(rig.player.calls).toContain("seek:4");

    const follow = screen.getByRole("button", { name: "Follow playhead" });
    expect(follow).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(follow);
    expect(follow).toHaveAttribute("aria-pressed", "false");
  });

  it("toggles playback with Space outside text entry", async () => {
    const { rig } = setup();
    await openProject();

    const before = rig.player.calls.filter((call) => call === "toggle").length;
    fireEvent.keyDown(document.body, { key: " " });
    expect(rig.player.calls.filter((call) => call === "toggle").length).toBe(
      before + 1,
    );

    fireEvent.keyDown(screen.getByLabelText("Practice speed"), { key: " " });
    expect(rig.player.calls.filter((call) => call === "toggle").length).toBe(
      before + 1,
    );
  });

  it("adds a bar-snapped section and loops it through the player", async () => {
    const { rig } = setup();
    await openProject();

    await userEvent.click(screen.getByRole("button", { name: "Add section" }));
    expect(
      await screen.findByTestId("section-block-section-1"),
    ).toHaveTextContent("Section 1");

    await userEvent.click(
      screen.getByRole("button", { name: "Loop Section 1" }),
    );
    expect(rig.player.calls).toContain(
      'setLoopRange:{"startSeconds":0,"endSeconds":8}',
    );
    expect(rig.player.calls).toContain("setLoopEnabled:true");
    expect(screen.getByLabelText("Section name section-1")).toBeInTheDocument();
  });

  it("runs analysis from the panel and updates the ribbon and readout", async () => {
    const { client } = setup({
      project: PROJECT_WITHOUT_ANALYSIS,
      autosaveDelayMs: 0,
    });
    await openProject();

    expect(screen.getByTestId("analysis-cache-badge")).toHaveTextContent(
      "Not analysed",
    );
    const start = vi.mocked(client.start);
    const status = vi.mocked(client.status);
    start.mockResolvedValue({
      id: "job-1",
      status: "running",
      progress: 0.5,
      message: "chords",
      error: null,
      snapshot: null,
    });
    const snapshot = {
      bpb: 4,
      bpm: 100,
      key: "G major",
      chords: [{ startSeconds: 0, endSeconds: 4, label: "G:maj" }],
      beats: [0, 0.6, 1.2, 1.8],
      bars: [0, 2.4],
      cached: true,
    };
    status.mockResolvedValue({
      id: "job-1",
      status: "succeeded",
      progress: 1,
      message: "done",
      error: null,
      snapshot,
    });

    await userEvent.click(screen.getByRole("button", { name: "Run analysis" }));

    await waitFor(() =>
      expect(screen.getByTestId("status-line")).toHaveTextContent(
        "Analysis complete",
      ),
    );
    expect(screen.getByTestId("key-readout")).toHaveTextContent("G major");
    expect(screen.getByText("G")).toBeInTheDocument();
    expect(screen.getByTestId("analysis-cache-badge")).toHaveTextContent(
      "Cached",
    );
  });

  it("refreshes the revision after analysis so the next autosave persists sections", async () => {
    const initial = PROJECT_WITHOUT_ANALYSIS;
    const api = makeApi(initial);
    let opens = 0;
    api.openProject = async (projectId: string) => {
      api.calls.push(`open:${projectId}`);
      opens += 1;
      return opens === 1 ? initial : { ...initial, revision: 5 };
    };
    const saved: Array<{
      state: ServerPracticeState;
      revision: number | undefined;
    }> = [];
    api.saveState = async (
      projectId: string,
      state: ServerPracticeState,
      revision?: number,
    ) => {
      api.calls.push(`save:${projectId}:${state.sections.length}`);
      saved.push({ state, revision });
      return (revision ?? 1) + 1;
    };

    const { client } = setup({
      project: initial,
      api,
      autosaveDelayMs: 5,
    });
    await openProject();
    const start = vi.mocked(client.start);
    const status = vi.mocked(client.status);
    start.mockResolvedValue({
      id: "job-1",
      status: "running",
      progress: 0.5,
      message: "chords",
      error: null,
      snapshot: null,
    });
    status.mockResolvedValue({
      id: "job-1",
      status: "succeeded",
      progress: 1,
      message: "done",
      error: null,
      snapshot: {
        bpb: 4,
        bpm: 100,
        key: "G major",
        chords: [{ startSeconds: 0, endSeconds: 4, label: "G:maj" }],
        beats: [0, 0.6, 1.2, 1.8],
        bars: [0, 2.4],
        cached: false,
      },
    });

    await userEvent.click(screen.getByRole("button", { name: "Run analysis" }));
    await waitFor(() =>
      expect(screen.getByTestId("status-line")).toHaveTextContent(
        "Analysis complete",
      ),
    );
    await waitFor(() =>
      expect(api.calls.filter((call) => call === "open:p1")).toHaveLength(2),
    );

    await userEvent.click(screen.getByRole("button", { name: "Add section" }));
    await waitFor(() =>
      expect(saved.some((entry) => entry.state.sections.length > 0)).toBe(true),
    );
    const persisted = saved.find((entry) => entry.state.sections.length > 0);
    expect(persisted?.state.sections[0].name).toBe("Section 1");
    expect(persisted?.revision).toBeGreaterThanOrEqual(5);
    expect(persisted?.revision).not.toBe(initial.revision);
    await waitFor(() =>
      expect(screen.getByTestId("save-status")).toHaveTextContent("saved"),
    );
  });

  it("autosaves section changes", async () => {
    const { api } = setup({ autosaveDelayMs: 5 });
    await openProject();

    await userEvent.click(screen.getByRole("button", { name: "Add section" }));

    await waitFor(() =>
      expect(api.saved.some((state) => state.sections.length > 0)).toBe(true),
    );
    await waitFor(() =>
      expect(screen.getByTestId("save-status")).toHaveTextContent("saved"),
    );
  });

  it("persists a chain loop and restores it as the practice loop", async () => {
    const base = payload();
    const sections = [
      {
        id: "s1",
        name: "Verse",
        start_bar: 0,
        end_bar: 1,
        start_seconds: 0,
        end_seconds: 2,
      },
      {
        id: "s2",
        name: "Bridge",
        start_bar: 2,
        end_bar: 3,
        start_seconds: 4,
        end_seconds: 6,
      },
    ];
    const raw = {
      ...base,
      document: { ...base.document, sections },
    } as unknown;
    const project = parseStudioProject(raw);
    const first = setup({ project, autosaveDelayMs: 5 });
    await openProject();

    fireEvent.click(screen.getByLabelText("Select Verse for loop chain"));
    fireEvent.click(screen.getByLabelText("Select Bridge for loop chain"));
    fireEvent.click(screen.getByTestId("section-chain-loop"));

    await waitFor(() =>
      expect(first.rig.player.getState().loopRange).toEqual({
        startSeconds: 0,
        endSeconds: 6,
      }),
    );
    expect(first.rig.player.getState().loopEnabled).toBe(true);
    expect(screen.getByTestId("status-line")).toHaveTextContent(
      "2 sections, 0.0-6.0 s",
    );
    await waitFor(() =>
      expect(
        first.api.saved.some(
          (state) =>
            state.loop?.start_frame === 0 &&
            state.loop?.end_frame === 6 * 44100,
        ),
      ).toBe(true),
    );
    const saved = first.api.saved.at(-1);
    expect(saved?.loop).toMatchObject({
      start_frame: 0,
      end_frame: 6 * 44100,
    });

    first.view.unmount();
    const reopened = parseStudioProject({
      ...base,
      document: {
        ...base.document,
        sections,
        loop: saved?.loop,
      },
    } as unknown);
    const second = setup({ project: reopened, autosaveDelayMs: 0 });
    await openProject();

    expect(second.rig.player.getState().loopRange).toEqual({
      startSeconds: 0,
      endSeconds: 6,
    });
    expect(second.rig.practice.getState().loopEnabled).toBe(true);
  });

  it("shows the engine's fallback notice", async () => {
    setup({ notice: "Stems unavailable; playing the mix." });
    await openProject();

    expect(screen.getByTestId("transport-notice")).toHaveTextContent(
      "Stems unavailable; playing the mix.",
    );
  });

  it("reports a failed project open without leaving the shell broken", async () => {
    setup({ failOpen: true });
    await screen.findByRole("button", { name: "Open Demo take" });
    await userEvent.click(
      screen.getByRole("button", { name: "Open Demo take" }),
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "server exploded",
    );
    expect(
      screen.getByText("Open a recording to see its waveform."),
    ).toBeInTheDocument();
    expect(screen.queryByTestId("chord-ribbon")).not.toBeInTheDocument();
  });
});

describe("App stem separation", () => {
  it("starts separation, shows determinate progress and cancels", async () => {
    const server = separationServer({ deferred: true });
    const { api, rigs } = separationApp({
      initial: PROJECT_WITHOUT_STEMS,
      client: server.client,
    });
    await openProject();
    chooseModel();

    fireEvent.click(screen.getByRole("button", { name: "Separate stems" }));
    await waitFor(() =>
      expect(server.client.start).toHaveBeenCalledWith("p1", "htdemucs_ft"),
    );
    expect(await screen.findByTestId("separation-progress")).toHaveAttribute(
      "aria-valuenow",
      "10",
    );
    expect(screen.getByTestId("separation-stage")).toHaveTextContent("running");

    await act(async () => {
      server.resolveStatus(
        separationJob("running", 0.6, { message: "separating window 2/4" }),
      );
    });
    await waitFor(() =>
      expect(screen.getByTestId("separation-progress")).toHaveAttribute(
        "aria-valuenow",
        "60",
      ),
    );
    expect(screen.getByTestId("separation-stage")).toHaveTextContent(
      "separating window 2/4 · 60%",
    );

    fireEvent.click(
      screen.getByRole("button", { name: "Cancel stem separation" }),
    );
    await waitFor(() =>
      expect(server.client.cancel).toHaveBeenCalledWith("sep-1"),
    );
    await act(async () => {
      server.resolveStatus(separationJob("running", 0.8));
    });
    await waitFor(() =>
      expect(screen.getByTestId("status-line")).toHaveTextContent(
        "Separation cancelled",
      ),
    );
    expect(
      screen.getByRole("button", { name: "Separate stems" }),
    ).toBeInTheDocument();
    expect(rigs).toHaveLength(1);
    expect(api.calls.filter((call) => call === "open:p1")).toHaveLength(1);
  });

  it("rebuilds the runtime with stems, preserving practice, loop and playing state", async () => {
    const server = separationServer({
      states: [
        separationJob("running", 0.3, { message: "loading model" }),
        separationJob("succeeded", 1, { message: "stems ready", stems: 4 }),
      ],
    });
    const { api, rigs } = separationApp({
      initial: PROJECT_WITHOUT_STEMS,
      refreshed: PROJECT,
      client: server.client,
    });
    await openProject();
    expect(rigs[0].player.getState().status).toBe("paused");
    expect(screen.queryByTestId("waveform-vocals")).not.toBeInTheDocument();
    expect(screen.getByTestId("stem-lanes")).toHaveAttribute(
      "data-stem-count",
      "0",
    );

    fireEvent.change(screen.getByLabelText("Practice speed"), {
      target: { value: "0.75" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Metronome" }));
    fireEvent.change(screen.getByLabelText("Count-in"), {
      target: { value: "1" },
    });
    await userEvent.click(screen.getByRole("button", { name: "Add section" }));

    const pane = screen.getByTestId("waveform-a1");
    fireEvent.mouseDown(pane, { clientX: 235, button: 0 });
    fireEvent.mouseMove(pane, { clientX: 470 });
    fireEvent.mouseUp(pane, { clientX: 470 });
    fireEvent.click(screen.getByRole("button", { name: "Loop" }));
    await waitFor(() =>
      expect(rigs[0].player.getState().loopRange).toEqual({
        startSeconds: 2,
        endSeconds: 4,
      }),
    );
    fireEvent.click(screen.getByTestId("time-ruler"), { clientX: 470 });
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    await waitFor(() =>
      expect(rigs[0].player.getState().status).toBe("playing"),
    );
    chooseModel();

    fireEvent.click(screen.getByRole("button", { name: "Separate stems" }));
    await waitFor(
      () =>
        expect(screen.getByTestId("status-line")).toHaveTextContent(
          "Stems ready",
        ),
      { timeout: 3000 },
    );

    expect(api.calls.filter((call) => call === "open:p1")).toHaveLength(2);
    expect(rigs).toHaveLength(2);
    const next = rigs[1];
    expect(next.player.getState()).toMatchObject({
      positionSeconds: 4,
      speed: 0.75,
      loopRange: { startSeconds: 2, endSeconds: 4 },
      loopEnabled: true,
      status: "playing",
    });
    expect(next.practice.getState()).toMatchObject({
      speed: 0.75,
      countInBars: 1,
      metronomeEnabled: true,
      metronomeVolume: 1,
      accentDownbeat: true,
    });
    expect(Object.keys(next.mixer.getState())).toEqual(
      expect.arrayContaining(["mix", "drums", "bass", "other", "vocals"]),
    );
    expect(next.mixer.getState().mix.muted).toBe(true);
    expect(next.player.calls).toContain("play");

    const mixer = within(screen.getByTestId("mixer"));
    expect(mixer.getByText("Mix")).toBeInTheDocument();
    expect(mixer.getByText("Bass")).toBeInTheDocument();
    expect(mixer.getByText("Drums")).toBeInTheDocument();
    expect(mixer.getByText("Other")).toBeInTheDocument();
    expect(mixer.getByText("Vocals")).toBeInTheDocument();
    expect(screen.getByTestId("section-block-section-1")).toHaveTextContent(
      "Section 1",
    );
  });

  it("does not start playback when separation completes on a paused project", async () => {
    const server = separationServer({
      states: [
        separationJob("running", 0.5, { message: "separating window 1/2" }),
        separationJob("succeeded", 1, { message: "stems ready", stems: 4 }),
      ],
    });
    const { api, rigs } = separationApp({
      initial: PROJECT_WITHOUT_STEMS,
      refreshed: PROJECT,
      client: server.client,
    });
    await openProject();
    expect(rigs[0].player.getState().status).toBe("paused");
    chooseModel();

    fireEvent.click(screen.getByRole("button", { name: "Separate stems" }));
    await waitFor(
      () =>
        expect(screen.getByTestId("status-line")).toHaveTextContent(
          "Stems ready",
        ),
      { timeout: 3000 },
    );

    expect(api.calls.filter((call) => call === "open:p1")).toHaveLength(2);
    expect(rigs).toHaveLength(2);
    expect(rigs[1].player.getState().status).toBe("paused");
    expect(rigs[1].player.calls).not.toContain("play");
  });

  it("shows a failure message and leaves playback usable", async () => {
    const server = separationServer({
      states: [
        separationJob("running", 0.2),
        separationJob("failed", 0.2, {
          message: "Demucs model bundle is missing",
          error: "Demucs model bundle is missing",
        }),
      ],
    });
    const { api, rigs } = separationApp({
      initial: PROJECT_WITHOUT_STEMS,
      refreshed: PROJECT,
      client: server.client,
    });
    await openProject();
    chooseModel();

    fireEvent.click(screen.getByRole("button", { name: "Separate stems" }));
    expect(await screen.findByTestId("separation-error")).toHaveTextContent(
      "Demucs model bundle is missing",
    );
    expect(api.calls.filter((call) => call === "open:p1")).toHaveLength(1);
    expect(rigs).toHaveLength(1);
    expect(
      screen.getByRole("button", { name: "Separate stems" }),
    ).toBeEnabled();

    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    await waitFor(() =>
      expect(rigs[0].player.getState().status).toBe("playing"),
    );
  });

  it("shows model states, starts with the selected model and reports the active one", async () => {
    const server = separationServer({
      states: [separationJob("succeeded", 1, { stems: 6 })],
    });
    const refreshed = sixStemProject("bs-roformer-sw");
    const { api } = separationApp({
      initial: PROJECT_WITHOUT_STEMS,
      refreshed,
      client: server.client,
      models: MODEL_RESPONSE,
    });
    await openProject();

    const select = (await screen.findByLabelText(
      "Separation model",
    )) as HTMLSelectElement;
    expect(select.value).toBe("");
    const options = Array.from(select.options).map((option) => ({
      label: option.textContent,
      disabled: option.disabled,
    }));
    expect(options).toEqual([
      { label: "Choose a model", disabled: true },
      { label: "Demucs htdemucs_ft", disabled: false },
      { label: "SCNet XL IHF", disabled: true },
      { label: "BS-RoFormer-SW", disabled: false },
    ]);
    expect(screen.queryByText(/make models-install/)).not.toBeInTheDocument();
    fireEvent.change(select, { target: { value: "bs-roformer-sw" } });
    expect(select.value).toBe("bs-roformer-sw");

    fireEvent.click(screen.getByRole("button", { name: "Separate stems" }));

    await waitFor(() =>
      expect(server.client.start).toHaveBeenCalledWith("p1", "bs-roformer-sw"),
    );
    expect(
      await screen.findByTestId("active-separation-model"),
    ).toHaveTextContent("Active model: BS-RoFormer-SW");
    expect(api.calls.filter((call) => call === "open:p1")).toHaveLength(2);
  });

  it("restores the stored model and renders six lanes and channels", async () => {
    const project = sixStemProject("bs-roformer-sw");
    const api = makeApi(project);
    api.fetchSeparationModels = async () => MODEL_RESPONSE;
    setup({ project, api });
    await openProject();

    await waitFor(() =>
      expect(screen.getByLabelText("Separation model")).toHaveValue(
        "bs-roformer-sw",
      ),
    );

    const laneHost = screen.getByTestId("stem-lanes");
    const laneIds = Array.from(laneHost.querySelectorAll(".waveform-pane")).map(
      (lane) => lane.getAttribute("data-testid"),
    );
    expect(laneIds).toEqual([
      "waveform-vocals",
      "waveform-drums",
      "waveform-bass",
      "waveform-other",
      "waveform-guitar",
      "waveform-piano",
    ]);

    const mixer = screen.getByTestId("mixer");
    for (const id of [
      "mix",
      "vocals",
      "drums",
      "bass",
      "other",
      "guitar",
      "piano",
    ]) {
      expect(
        within(mixer).getByTestId(`mixer-channel-${id}`),
      ).toBeInTheDocument();
    }
    expect(
      within(mixer).getByText("Active model: BS-RoFormer-SW"),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("time-ruler"), { clientX: 470 });
    await waitFor(() =>
      expect(screen.getByTestId("transport-position")).toHaveTextContent(
        "0:04.0",
      ),
    );
    const mixX = screen.getByTestId("waveform-playhead-a1").getAttribute("x1");
    for (const label of [
      "vocals",
      "drums",
      "bass",
      "other",
      "guitar",
      "piano",
    ]) {
      expect(
        screen.getByTestId(`waveform-playhead-${label}`).getAttribute("x1"),
      ).toBe(mixX);
    }
  });

  it("leaves the model unselected when the stored model is unavailable", async () => {
    const project = sixStemProject("retired-model");
    setup({ project });
    await openProject();

    expect(await screen.findByLabelText("Separation model")).toHaveValue("");
  });

  it("offers Re-separate without a descriptive cache note when stems exist", async () => {
    const server = separationServer();
    separationApp({ initial: PROJECT, client: server.client });
    await openProject();

    expect(
      screen.getByRole("button", { name: "Re-separate" }),
    ).toBeInTheDocument();
    expect(screen.queryByTestId("separation-hint")).toBeNull();
  });

  it("ignores a slow earlier openProject before it can dispose the newer transport (M1)", async () => {
    const projectA = { ...PROJECT_WITHOUT_STEMS, id: "p1", title: "Slow A" };
    const projectB = {
      ...PROJECT_WITHOUT_STEMS,
      id: "p2",
      title: "Fast B",
      asset: { ...PROJECT_WITHOUT_STEMS.asset, id: "a2" },
    };
    let resolveA!: (value: StudioProject) => void;
    const slowA = new Promise<StudioProject>((resolve) => {
      resolveA = resolve;
    });
    const openedIds: string[] = [];
    const disposedIds: string[] = [];
    const transport = createShellTransport((project) => {
      openedIds.push(project.id);
      const rig = makeRig(project);
      return {
        ...rig.runtime,
        dispose: () => {
          disposedIds.push(project.id);
        },
      };
    });
    const baseApi = makeApi(projectA);
    const api: ShellApi = {
      ...baseApi,
      async listLibrary() {
        return [
          {
            id: "p1",
            title: "Slow A",
            durationSeconds: 8,
            sampleRate: 48_000,
            channels: 2,
            importedAt: "2026-01-01T00:00:00Z",
            projectId: "p1",
          },
          {
            id: "p2",
            title: "Fast B",
            durationSeconds: 8,
            sampleRate: 48_000,
            channels: 2,
            importedAt: "2026-01-01T00:00:00Z",
            projectId: "p2",
          },
        ];
      },
      async openProject(id: string) {
        return id === "p1" ? slowA : projectB;
      },
    };

    render(
      <App
        api={api}
        transport={transport}
        setupClient={createFakeSetupClient(readySetupStatus())}
        separationClient={separationServer().client}
      />,
    );

    await screen.findByRole("button", { name: "Open Slow A" });
    fireEvent.click(screen.getByRole("button", { name: "Open Slow A" }));
    fireEvent.click(screen.getByRole("button", { name: "Open Fast B" }));

    await waitFor(() =>
      expect(screen.getByTestId("status-line")).toHaveTextContent(
        "Loaded Fast B",
      ),
    );
    expect(openedIds).toEqual(["p2"]);

    // Now let Slow A finish; it must never call transport.open("p1") or dispose p2.
    await act(async () => {
      resolveA(projectA);
      await new Promise((resolve) => window.setTimeout(resolve, 20));
    });
    expect(openedIds).toEqual(["p2"]);
    expect(disposedIds).toEqual([]);
    expect(screen.getByTestId("status-line")).toHaveTextContent(
      "Loaded Fast B",
    );
  });
});
