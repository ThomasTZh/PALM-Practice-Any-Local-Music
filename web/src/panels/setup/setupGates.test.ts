import { describe, expect, it } from "vitest";

import {
  setupBundledComponents,
  setupGates,
  setupLicenceComponents,
  type SetupStatus,
} from "../../state/setup";

function status(
  readiness: Partial<SetupStatus["readiness"]>,
  platform = "linux",
  mode: "packaged" | "source" = "packaged",
): SetupStatus {
  return {
    mode,
    platform,
    checks: {
      ffmpeg: { ok: true },
      ffprobe: { ok: true },
    },
    readiness: {
      ready: false,
      checks_ok: true,
      tools_ready: true,
      media_tools_ready: true,
      environment_ready: true,
      model_ready: true,
      requires_model_choice: false,
      ...readiness,
    },
  } as unknown as SetupStatus;
}

describe("separation setup gates", () => {
  it("disables Separate with a CPU environment setup path", () => {
    const gates = setupGates(status({ environment_ready: false }));
    expect(gates.canSeparate).toBe(false);
    expect(gates.separateReason).toContain("CPU or CUDA inference environment");
    expect(gates.separateReason).toContain("Open Setup");
  });

  it("points a stale installed environment at the repair action", () => {
    const stale = status({
      environment_ready: false,
      environment_installed: true,
      requires_environment_repair: true,
    });
    stale.environments = {
      cpu: {
        variant: "cpu",
        installed: true,
        complete: false,
        path: "/data/environments/cpu",
        python: "/data/environments/cpu/bin/python",
        project: "/app/analysis/envs/cpu",
        uv: "/app/bin/uv",
      },
    };
    const gates = setupGates(stale);
    expect(gates.canSeparate).toBe(false);
    // Chord/key/beat analysis uses Sonic Annotator / Vamp and does not require
    // the PyTorch separation environment.
    expect(gates.canAnalyze).toBe(true);
    expect(gates.analyzeReason).toBeNull();
    expect(gates.separateReason).toContain("Repair environment");
  });

  it("allows analysis without a CPU/CUDA environment when bundled tools are ready", () => {
    const gates = setupGates(
      status({ environment_ready: false, model_ready: false }, "macos"),
    );
    expect(gates.canImport).toBe(true);
    expect(gates.canAnalyze).toBe(true);
    expect(gates.analyzeReason).toBeNull();
    expect(gates.canSeparate).toBe(false);
  });

  it("keeps import, analysis, and already-installed separation working when low-disk check fails on APFS (M3, F4)", () => {
    const lowDiskInstalled = status({}, "macos");
    lowDiskInstalled.checks = {
      ffmpeg: { ok: true, status: "ok", detail: "ffmpeg ok" },
      ffprobe: { ok: true, status: "ok", detail: "ffprobe ok" },
      glibc: { ok: true, status: "ok", detail: "not required on macOS" },
      disk: {
        ok: false,
        status: "missing",
        detail: "3000 MiB free; 5120 MiB required",
      },
    };
    const installedGates = setupGates(lowDiskInstalled);
    expect(installedGates.canImport).toBe(true);
    expect(installedGates.importReason).toBeNull();
    expect(installedGates.canAnalyze).toBe(true);
    expect(installedGates.analyzeReason).toBeNull();
    expect(installedGates.canSeparate).toBe(true);
    expect(installedGates.separateReason).toBeNull();

    // Before a model/env is installed, low disk still gates separation downloads.
    const lowDiskUninstalled = status({ model_ready: false }, "macos");
    lowDiskUninstalled.checks = lowDiskInstalled.checks;
    const uninstalledGates = setupGates(lowDiskUninstalled);
    expect(uninstalledGates.canImport).toBe(true);
    expect(uninstalledGates.canAnalyze).toBe(true);
    expect(uninstalledGates.canSeparate).toBe(false);
    expect(uninstalledGates.separateReason).toContain("system checks");
  });

  it("disables Separate with a model setup path", () => {
    const gates = setupGates(status({ model_ready: false }));
    expect(gates.canSeparate).toBe(false);
    expect(gates.separateReason).toContain("separation model");
    expect(gates.separateReason).toContain("Open Setup");
  });

  it("enables Separate only when environment and model are ready", () => {
    const gates = setupGates(status({}));
    expect(gates.canSeparate).toBe(true);
    expect(gates.separateReason).toBeNull();
  });
});

describe("Windows bundled analysis", () => {
  it("enables analysis when bundled Sonic/Vamp tools are present", () => {
    const base = status({}, "windows") as unknown as SetupStatus & {
      tools: Record<string, unknown>;
    };
    base.tools = {
      sonic_visualiser: {
        installed: true,
        path: "C:/PALM/tools/sonic-annotator",
        license: "GPL-2.0-or-later",
      },
      vamp_plugin_pack: {
        installed: true,
        path: "C:/PALM/tools/vamp-plugins",
        license: "AGPL-3.0",
      },
    };
    const gates = setupGates(base);
    expect(gates.canAnalyze).toBe(true);
    expect(gates.analyzeReason).toBeNull();
    expect(gates.canSeparate).toBe(true);
  });

  it("reports missing bundled tools without the old platform blocker", () => {
    const gates = setupGates(status({ tools_ready: false }, "windows"));
    expect(gates.canAnalyze).toBe(false);
    expect(gates.analyzeReason).not.toContain(
      "no 64-bit Vamp plugin distribution",
    );
    expect(gates.canSeparate).toBe(true);
  });
});

describe("macOS bundled tool labels", () => {
  it("labels macOS bundled FFmpeg, Sonic Annotator, and GPL Vamp plugins accurately", () => {
    const mac = status({}, "macos");
    mac.mediaTools = {
      ffmpeg: {
        installed: true,
        path: "/Applications/PALM.app/Contents/Resources/app/tools/ffmpeg/ffmpeg",
        version: "9.0.2",
        build: "bundled macOS FFmpeg",
        license: "GPL-3.0-or-later",
        source_url: "https://ffmpeg.martin-riedl.de/",
      },
      ffprobe: {
        installed: true,
        path: "/Applications/PALM.app/Contents/Resources/app/tools/ffmpeg/ffprobe",
        version: "9.0.2",
        build: "bundled macOS FFmpeg",
        license: "GPL-3.0-or-later",
        source_url: "https://ffmpeg.martin-riedl.de/",
      },
    };
    mac.tools = {};
    mac.environments = {};
    mac.environmentVariants = ["cpu"];
    mac.models = [];

    const components = setupLicenceComponents(mac);
    const byId = Object.fromEntries(components.map((c) => [c.id, c]));
    expect(byId["media-ffmpeg"].requirementLabel).toBe("Bundled with PALM");
    expect(byId["tool-sonic"].requirementLabel).toBe("Bundled with PALM");
    expect(byId["tool-vamp"].requirementLabel).toBe("Bundled with PALM");
    expect(byId["tool-vamp"].licence).toBe("GPL-2.0-or-later");
    expect(byId["tool-vamp"].name).toContain("QM Vamp");

    const bundled = setupBundledComponents(mac);
    expect(bundled.some((c) => c.id === "bundled-ffmpeg")).toBe(true);
    expect(bundled.some((c) => c.id === "bundled-sonic-annotator")).toBe(true);
    expect(bundled.some((c) => c.id === "bundled-vamp-plugins")).toBe(true);
  });

  it("does not mislabel macOS source-mode tools as bundled (F1)", () => {
    const macSource = status({ tools_ready: false }, "macos", "source");
    macSource.mediaTools = {};
    macSource.tools = {};
    macSource.environments = {};
    macSource.environmentVariants = ["cpu"];
    macSource.models = [];

    const components = setupLicenceComponents(macSource);
    const byId = Object.fromEntries(components.map((c) => [c.id, c]));
    expect(byId["tool-sonic"].requirementLabel).toBe(
      "Optional (needed for analysis)",
    );
    expect(byId["tool-vamp"].requirementLabel).toBe(
      "Optional (needed for analysis)",
    );
    expect(byId["tool-vamp"].size).toBe("built from pinned source");

    const gates = setupGates(macSource);
    expect(gates.canAnalyze).toBe(false);
    expect(gates.analyzeReason).toContain("Open Setup to install them");
    expect(gates.analyzeReason).not.toContain("Reinstall PALM");
  });
});
