# PALM: Practice Any Local Music

This project provides a free music practice room that runs on your own computer
for recordings you already own. It splits a song into separate singing, drums,
bass, and other instruments, shows the chords and the beat, slows playback down
without making the music sound higher or lower, and lets you loop sections to
practise. Everything stays on your computer with no account and no upload, and
all automated checks pass on a clean copy of the code.

## Purpose and gaps

PALM exists to practise a song against its own harmony, tempo, and form without
uploading recordings to an online service.

- **Gap:** Existing practice tools split the workflow: cloud services such as
  Moises [1] separate instruments and provide practice controls only after
  uploading audio, analysis tools such as Sonic Visualiser [2] show chords and
  beats without a practice mixer, and separation utilities such as Ultimate
  Vocal Remover [3] export tracks without a bar-snapped practice player.
- **Approach:** PALM runs audio import, instrument separation, chord/key/beat
  analysis, and pitch-preserving slow-down playback locally in one browser
  interface attached to a shared bar grid.

## Features

- **Native control window and launcher:** Launch `bin/palm` (Linux), `PALM.exe`
  (Windows beta, built from `packaging/windows/palm_launcher.c`), or `PALM.app`
  (macOS experimental, built from `packaging/macos/palm_launcher.c`) to start
  the loopback server, open the browser once, view logs, and stop cleanly via
  **Quit** or `Cmd+Q` (closing only the browser tab leaves the server running).
- **Local import and project store:** `basseparate serve` probes local audio or
  video files with FFprobe, decodes one canonical PCM copy at the project rate,
  writes waveform peaks, and stores atomic versioned projects.
- **Consent-gated separation models:** The first-run setup page and mixer offer
  three equal, SHA-256-verified choices with no default: `htdemucs_ft` (four
  stems), `scnet-xl-ihf` (four stems), and `bs-roformer-sw` (six stems adding
  guitar and piano), installed through setup or `make models-install ID=...`
  with per-model caching, progress, and cancellation [4][14][15][16].
- **Chord, key, and beat analysis:** The **Analyse** control runs Chordino
  (NNLS-Chroma), QM Key Detector, and QM Bar and Beat Tracker through Sonic
  Annotator or the Piper host, persisting chords, key, and the bar/beat grid
  [2][5][6][7][8].
- **Practice transport and timeline:** Play/pause (also bound to Space outside
  text fields), seek, 0.25x to 2x speed with preserved pitch via WebAssembly
  Signalsmith Stretch [9], metronome, count-in (audible even with the metronome
  off), bar-snapped sections with drag-to-move/resize and chain looping, synced
  stem waveforms, chord ribbon, C1-C8 semitone spectrogram, and 16-bit WAV
  mixdown export (via API).
- **Offline verification harness:** `Makefile` targets (`make doctor`,
  `make fixtures`, `make test-backend`, `make test-web`, `make build-web`,
  `make gate`) and `packaging/verify-clean-room.sh` check linting, strict
  typing, deterministic fixtures, licences, backend/web suites, and packaged
  layouts.

## Not for / limitations

- **Local single-user use only:** The server listens on loopback only. There are
  no accounts, cloud storage, multi-user sessions, streaming downloads, or
  mobile builds.
- **Platform maturity and GPU boundaries:** Linux x86_64 is the supported target
  (CPU and NVIDIA CUDA). Windows x64 is an unsigned, CPU-only beta (no CUDA or
  GPU support; Windows SmartScreen may warn; owner-laptop acceptance is recorded
  in [docs/acceptance/windows-beta.md](docs/acceptance/windows-beta.md)). macOS
  Apple Silicon (arm64) is an unsigned, non-notarized, CPU-first experimental
  build pending manual acceptance
  ([docs/acceptance/macos-experimental.md](docs/acceptance/macos-experimental.md)).
- **No UI pitch shifting:** Speed changes preserve original pitch; pitch
  shifting is deliberately not exposed in the interface.
- **No bundled weights or inference environments:** Model weights and PyTorch
  environments are never committed to git or bundled in release packages. Setup
  downloads only what you select after licence review. Demucs weights are
  research use only, SCNet weights have no separate weight licence, and the
  BS-RoFormer-SW mirror has an unknown upstream weight licence (private use
  only).
- **Analysis behaviour:** Chordino spellings and QM Key Detector relative
  major/minor outputs depend on upstream plugin behaviour; beatless sustained
  pads produce plugin-default tempo estimates.
- **Linux FFmpeg compliance boundary:** The Martin Riedl Linux x86_64 FFmpeg
  9.0.2 build (`1789931100_9.0.2`) is compiled with `--enable-nonfree` and
  reports that it is not legally redistributable, so it is never committed or
  bundled in a public Linux release archive.
- **Not tested in this release check:** NVIDIA CUDA separation timing, real
  model separation runs on this clean checkout, browser Playwright end-to-end
  tests without optional downloaded analysis tools, formal audible listening
  verification, and Apple Silicon macOS hardware acceptance.

## Screenshots

![Practice view showing mix and four separated stem waveforms, chord ribbon, bar grid, and a looped section for the CC0 recording Eat](assets/screenshot.png)

Practice view after analysis and four-stem Demucs separation of "Eat" by
HoliznaCC0 from the OpenGameArt Funk Collection (CC0 1.0) [13]; installing
`bs-roformer-sw` adds guitar and piano lanes. No audio file is distributed in
this repository; capture details are in [assets/README.md](assets/README.md).

## Reproduction environment

| Component | Requirement |
| --- | --- |
| Operating system | Linux x86_64 (verified on Nobara Linux 44; CI also tests Ubuntu 22.04, Windows 2022, and macOS 15) |
| Python / package manager | Python 3.11.15 (`>=3.11,<3.12`), uv 0.12.0 |
| Node.js / package manager | Node.js 22.22.2, pnpm 12.15.0 |
| Media tools | FFmpeg and FFprobe (verified with host 8.1.3; 9.0.2 pinned in pre-built Windows/macOS packages) |
| Pinned Python runtime | FastAPI 0.142.0, Starlette 1.10.0, Uvicorn 0.54.0, Pydantic 2.13.5, pydantic-settings 2.15.0, NumPy 2.4.6, psutil 7.2.2, platformdirs 4.12.1 (`pyproject.toml`, `uv.lock`) |
| Pinned web stack | React 19.3.0, React DOM 19.3.0, Vite 8.3.1, TypeScript 5.9.3, Vitest 5.0.2, Playwright 1.63.0 (`web/package.json`) |
| Optional separation environments | Demucs 4.1.0, MSST 0.1.0, PyTorch 2.9.1 (`analysis/envs/*/uv.lock`, `analysis-models/uv.lock`) |
| Hardware | x86_64 CPU (optional NVIDIA GPU with CUDA on Linux only) |
| Input | Six deterministic synthetic WAV fixtures in `tests/fixtures/audio/` generated by `make fixtures`; no third-party audio |

## Install and run

### Pre-built platform releases

Download the platform asset and `SHA256SUMS` from the GitHub Releases page,
verify the SHA-256 checksum, then launch the native control window:

- **Linux x86_64 (supported):** Extract `PALM-<version>-linux-x86_64.tar.gz` and
  launch the included `palm.desktop` entry or `./bin/palm`.
- **Windows x64 (unsigned CPU-only beta):** Run
  `PALM-<version>-windows-x86_64-installer.exe`, which defaults to an elevated
  all-users install under `C:\Program Files\PALM` with one UAC consent prompt
  (choose **Install for me only** in the install-mode dialog or pass
  `/CURRENTUSER` for a no-admin per-user install under
  `%LOCALAPPDATA%\Programs\PALM`), or extract
  `PALM-<version>-windows-x86_64.zip` and double-click `PALM.exe`. Pre-built
  Windows beta packages bundle FFmpeg/FFprobe, Sonic Annotator, and 64-bit
  QM/Chordino Vamp plugins with their licences and source archives; setup
  downloads only the CPU runtime and chosen separation model after consent.
- **macOS Apple Silicon (unsigned experimental):** Open
  `PALM-<version>-macos-arm64.dmg` and drag `PALM.app` onto **Applications**.
  Because this experimental build is ad-hoc signed and not notarized, macOS 15+
  attaches `com.apple.quarantine` to nested libraries/executables on browser
  downloads and **System Settings > Privacy & Security > Open Anyway** may still
  block nested libraries. Run once in Terminal:
  `xattr -dr com.apple.quarantine /Applications/PALM.app`, then double-click
  `PALM.app` in Finder (subsequent launches open directly with no Terminal).

See [docs/portable.md](docs/portable.md),
[packaging/release-notes.md](packaging/release-notes.md),
[docs/architecture.md](docs/architecture.md),
[docs/api.md](docs/api.md), and
[docs/troubleshooting.md](docs/troubleshooting.md) for detailed guides.

### From a source checkout

```bash
# 1. Obtain
git clone https://github.com/ThomasTZh/PALM-Practice-Any-Local-Music.git
cd PALM-Practice-Any-Local-Music

# 2. Install Python (uv >= 0.11.0) and web dependencies
uv sync
pnpm install

# 3. Build the web UI and verify deterministic audio fixtures
make build-web
.venv/bin/python scripts/studio.py fixtures-check

# 4. Run the local server (isolated data directory)
PYTHONPATH=src .venv/bin/python -m basseparate.cli serve --no-browser --port 0 --data-root /tmp/palm-demo
```

Optional external tools and separation models (downloaded only on explicit user
request into gitignored `storage/` and `models/` directories; never committed):

```bash
make install-tools                        # Linux x86_64: Sonic Visualiser/Piper + Vamp pack; macOS arm64: Sonic Annotator + source-built QM/NNLS-Chroma plugins (needs Xcode CLT + brew install boost)
make install-tools ACCEPT_MODEL_TERMS=1   # also fetch Demucs htdemucs_ft weights after reviewing terms
make models-list                          # list available separation models and status
make models-install ID=scnet-xl-ihf       # or ID=bs-roformer-sw (optional models)
```

Expected output from step 4: the server prints `bootstrap: http://127.0.0.1:<port>/`.
Requesting `GET http://127.0.0.1:<port>/api/health` returns HTTP 200 JSON with
`"status": "ok"`, `"version": "0.1.0-dev"`, `"data_root": "/tmp/palm-demo"`, and
`"ui": true` (after `make build-web`). `GET /api/setup/status` returns platform,
mode, and the three model entries (`htdemucs_ft`, `scnet-xl-ihf`,
`bs-roformer-sw`).

## Uninstall

- **Linux portable tar:** Run `./bin/palm --stop`, delete the extracted app
  folder, and remove `~/.local/share/applications/palm.desktop` and
  `~/.local/bin/palm` if installed. Your projects, models, and tools in
  `~/.local/share/palm` are left in place; delete that folder only after backing
  up `projects/`, `assets/`, and `uploads/`.
- **Windows beta installer:** Remove PALM via Windows **Installed apps**. The
  uninstaller offers **Remove PALM only** (default, keeps
  `%LOCALAPPDATA%\palm`), **Remove PALM and all user data**, and **Cancel**.
  Silent uninstall (`/VERYSILENT`) removes only the application and keeps user
  data. For the portable ZIP, click **Quit** in the control window and delete
  the extracted folder.
- **macOS experimental:** Click **Quit** in the control window and move
  `PALM.app` to the Trash. `~/Library/Application Support/palm` is preserved
  unless deleted separately.
- **Source checkout:** No system files are installed; remove the cloned
  repository directory and optionally `~/.local/share/basseparate`.

## Layout

| Component | Path | Contents | Class |
| --- | --- | --- | --- |
| Backend service and API | `src/basseparate/` | FastAPI server, project store, media/peaks, analysis backends, stem jobs, setup routes, native Tk control window, launcher | Original |
| Web interface and state | `web/src/panels/`, `web/src/state/`, `web/src/api/` | React UI panels (library, mixer, waveforms, chords, sections, spectrogram, transport, setup wizard) | Original |
| Playback and spectrogram engines | `web/src/player/`, `web/src/spectrogram/` | AudioWorklet transport, PCM streaming, count-in, metronome, STFT worker | Original |
| Separation workers and manifests | `analysis/`, `analysis-models/` | Demucs and MSST inference wrappers, `models.json`, `checkpoints.json`, locked CPU/CUDA/macOS/Windows environment specs | Original |
| Build, setup, and packaging scripts | `scripts/`, `Makefile`, `packaging/`, `.github/workflows/` | Fixture generator, consent-gated tool/model installers, Linux/Windows/macOS packagers, Win32 launcher source (`palm_launcher.c`), Inno script (`PALM.iss`), CI workflows | Original |
| Automated tests and synthetic fixtures | `tests/`, `web/e2e/` | Python unit/integration suites, Playwright e2e specs, six deterministic synthetic WAV fixtures | Original |
| Documentation and screenshot | `docs/`, `assets/` | Architecture, API, portable guide, troubleshooting, acceptance kits, CC0 practice-view screenshot | Original |
| Stretch WebAssembly modules | `web/src/player/stretch/dist/` | Scalar and SIMD WASM modules built from unmodified MIT Signalsmith Stretch and Linear [9] with original `stretch_wrapper.cpp` via Emscripten [10] | Third-party compiled artifact |
| Third-party notices and manifest | `THIRD_PARTY.md`, `THIRD_PARTY_DOWNLOADS.md`, `licenses/` | Attribution records, download pins, SHA-256 digests, and upstream licence texts | Third-party records |
| Python, web, and ML libraries | N/A | FastAPI [11], React [12], NumPy, psutil, Demucs [4], MSST [15], PyTorch; installed from pinned lockfiles, not copied | Third-party |
| Media and analysis tools | N/A | FFmpeg/FFprobe, Sonic Visualiser/Piper [2], Sonic Annotator, Vamp SDK [5], NNLS-Chroma [6], QM plugins [7], BeatRoot [8]; never committed to git | Third-party |
| Separation model weights | N/A | `htdemucs_ft` [4], `scnet-xl-ihf` [14][15], `bs-roformer-sw` [16]; downloaded only after explicit consent, never committed or bundled | Third-party |

Complete third-party attribution, pinned revisions, licences, and rebuild
instructions are in [THIRD_PARTY.md](THIRD_PARTY.md).

## Results

Verified on a clean checkout of this release branch (Linux x86_64, Nobara Linux
44, Python 3.11.15, Node.js 22.22.2, without optional downloaded tools or model
weights):

| Test / metric | Conditions | Result |
| --- | --- | --- |
| Python lint and formatting | `ruff check src scripts tests` and `ruff format --check src scripts tests` | Pass (125 files formatted, 0 issues) |
| Strict Python typing | `mypy` (`strict = true`) | Pass (0 issues in 43 source files) |
| Deterministic audio fixtures | `python scripts/studio.py fixtures-check` | Pass (6/6 WAV fixtures match generator byte for byte) |
| Licence, control, and package audits | `pytest -q tests/unit/test_licenses tests/unit/test_control tests/integration/test_package tests/integration/test_package_audit tests/integration/test_package_windows tests/integration/test_package_macos` | Pass (36 passed, 23 skipped for unbuilt/OS-specific package tests) |
| Clean-checkout Python suite | `pytest -q` excluding 17 tests requiring optional downloaded Piper/Vamp tools or `htdemucs_ft` weights | Pass (507 passed, 43 skipped, 17 deselected in 41.39 s) |
| Local server smoke test | `python -m basseparate.cli serve --no-browser --port 0 --data-root <tmp>` followed by `GET /api/health` and `GET /api/setup/status` | Pass (HTTP 200 `"status": "ok"`, 3 models listed, clean SIGTERM shutdown) |
| Web typecheck and production build | `tsc --noEmit -p tsconfig.json` and `vite build` on clean release copy | Pass (0 TS errors; 94 modules bundled in 264 ms) |
| Web unit and WASM engine tests | `vitest run --passWithNoTests` on clean release copy | Pass (58/58 test files, 573/573 tests passed in 205.07 s) |
| Clean-room shell script syntax | `bash -n packaging/verify-clean-room.sh` | Pass |

Not run in this clean-checkout verification: the 17 Python tests that depend on
user-downloaded Sonic Visualiser/Vamp tools or `htdemucs_ft` weights, opt-in
real separation runs (`make test-separation`, `make test-models-real`), CUDA GPU
separation benchmarks, Playwright browser suites, fresh binary package builds,
and Apple Silicon macOS hardware acceptance.

## Acknowledgements

- Demucs and `htdemucs_ft`: Simon Rouard, Francisco Massa, and Alexandre
  Defossez (Meta AI Research) [4].
- SCNet and MSST: Weinan Tong, Jiaxu Zhu, Jun Chen, Shiyin Kang, Tao Jiang, Yang
  Li, Zhiyong Wu, and Helen Meng [14]; ZFTurbo and Music-Source-Separation-Training
  contributors [15].
- BS-RoFormer-SW: Wei-Tsung Lu, Ju-Chiang Wang, Qiuqiang Kong, and Yun-Ning Hung
  [16]; six-stem SW weights by jarredou, mirrored by FractalSurfer.
- Sonic Visualiser, Piper, Sonic Annotator, Vamp Plugin SDK, and Vamp Plugin
  Pack: Chris Cannam, Queen Mary University of London, and contributors [2][5].
- NNLS-Chroma / Chordino: Matthias Mauch and contributors [6].
- QM Vamp Plugins: Katy Noland, Christian Landone, Matthew Davies, and Chris
  Cannam [7]; BeatRoot: Simon Dixon [8].
- Signalsmith Stretch and Linear: Geraint Luff / Signalsmith Audio Ltd. [9];
  Emscripten: Emscripten authors [10].
- FFmpeg developers, Python Software Foundation, Astral (`uv`), FastAPI [11],
  React [12], Vite, Vitest, and Playwright maintainers.
- HoliznaCC0 and OpenGameArt for the CC0 1.0 recording "Eat" shown in the
  screenshot [13].
- See [THIRD_PARTY.md](THIRD_PARTY.md) for complete attribution, pinned
  revisions, and licence records.

## References

1. Moises. https://moises.ai/
2. Cannam, C., Landone, C., & Sandler, M. (2010). Sonic Visualiser: An Open Source Application for Viewing, Analysing, and Annotating Music Audio Files. ACM Multimedia 2010. https://doi.org/10.1145/1873951.1874248; Sonic Visualiser 5.2.1: https://github.com/sonic-visualiser/sonic-visualiser/releases/tag/sv_v5.2.1 (GPL-2.0-or-later); Sonic Annotator 1.7: https://github.com/sonic-visualiser/sonic-annotator/releases/tag/sonic-annotator-1.7 (GPL-2.0-or-later).
3. Ultimate Vocal Remover GUI. https://github.com/Anjok07/ultimatevocalremovergui (MIT).
4. Rouard, S., Massa, F., & Defossez, A. (2023). Hybrid Transformers for Music Source Separation. ICASSP 2023. https://arxiv.org/abs/2111.03600; code commit `b1ea86542ca11d7695cba4238909f461752283b5`: https://github.com/facebookresearch/demucs (MIT code; research-use weights).
5. Vamp Plugin SDK (`44c2487763eb248a933e9eff9169cfadee375009`). https://github.com/c4dm/vamp-plugin-sdk (MIT-style permissive); Vamp Plugin Pack 2.0: https://github.com/vamp-plugins/vamp-plugin-pack/releases/tag/v2.0 (AGPL-3.0 pack).
6. Mauch, M., & Dixon, S. (2010). Approximate Note Transcription for the Improved Identification of Difficult Chords. ISMIR 2010; NNLS-Chroma / Chordino (`4c5f214a75cb354f8d8c933e161377c5b4d83713`): https://github.com/c4dm/nnls-chroma (GPL-2.0-or-later).
7. Queen Mary Vamp Plugins (`c918afc070f79489758bb2dab6895972bd82066b`) and QM-DSP (`e34a3cc188332ed7c33cd9257ef164de5b587191`). https://github.com/c4dm/qm-vamp-plugins, https://github.com/c4dm/qm-dsp (GPL-2.0-or-later).
8. Dixon, S. (2007). Evaluation of the Audio Beat Tracking System BeatRoot. Journal of New Music Research, 36(1). BeatRoot Vamp plugin: https://code.soundsoftware.ac.uk/projects/beatroot-vamp (GPL-2.0-or-later).
9. Signalsmith Stretch (`a670068d9aeb64913331d5cc29337b19a457a7df`): https://github.com/Signalsmith-Audio/signalsmith-stretch (MIT); Signalsmith Linear (tag `0.6.4`, `de55e6a50ffcf6f8f43f649692d94691c7025151`): https://github.com/Signalsmith-Audio/linear (MIT).
10. Emscripten 4.0.23. https://emscripten.org/ (MIT and University of Illinois/NCSA).
11. FastAPI 0.142.0. https://github.com/fastapi/fastapi (MIT).
12. React 19.3.0. https://github.com/facebook/react (MIT).
13. HoliznaCC0. Funk Collection ("Eat", track 01). OpenGameArt. https://opengameart.org/content/funk-collection (CC0 1.0 Public Domain).
14. Tong, W., Zhu, J., Chen, J., Kang, S., Jiang, T., Li, Y., Wu, Z., & Meng, H. (2024). SCNet: Sparse Compression Network for Music Source Separation. ICASSP 2024. https://arxiv.org/abs/2401.13276
15. Music-Source-Separation-Training (MSST) v1.0.15. https://github.com/ZFTurbo/Music-Source-Separation-Training/releases/tag/v1.0.15 (MIT code; SCNet XL IHF weights have no separate weight licence).
16. Lu, W.-T., Wang, J.-C., Kong, Q., & Hung, Y.-N. (2024). Music Source Separation with Band-Split RoPE Transformer. ICASSP 2024. https://arxiv.org/abs/2309.02612; BS-RoFormer-SW six-stem mirror (`2b98254b19bdab07ce225d884ec4aa9dd8aafce1`): https://huggingface.co/FractalSurfer/BS-RoFormer-SW-6stem (unknown upstream weight licence; private use only).

## Licenses

- **Original files:** MIT License; see [LICENSE](LICENSE), which lists the
  original files it covers (also mirrored in
  [licenses/LICENSE](licenses/LICENSE) for packaged builds).
- **Third-party components:** Retained under their respective licences (MIT,
  BSD-3-Clause, Apache-2.0, PSF-2.0, GPL-2.0-or-later, GPL-3.0-or-later,
  AGPL-3.0); see [THIRD_PARTY.md](THIRD_PARTY.md),
  [THIRD_PARTY_DOWNLOADS.md](THIRD_PARTY_DOWNLOADS.md),
  [licenses/third_party/manifest.json](licenses/third_party/manifest.json), and
  [web/src/player/stretch/NOTICES-signalsmith.md](web/src/player/stretch/NOTICES-signalsmith.md).
- **Obtained separately by the user:** Separation model weights (`htdemucs_ft`,
  `scnet-xl-ihf`, `bs-roformer-sw`), optional PyTorch inference environments,
  and (for source checkouts) system or setup-downloaded FFmpeg, Sonic
  Visualiser/Piper, and Vamp plugins.
