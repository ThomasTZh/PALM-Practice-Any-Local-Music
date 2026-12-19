# Third-party software, attribution, and modifications

PALM's original application source is licensed under the MIT License
([LICENSE](LICENSE) and [licenses/LICENSE](licenses/LICENSE)). The third-party
components, tools, runtime packages, compiled audio modules, and model weights
listed below keep their own terms; nothing in this repository grants a licence
to them.

The machine-readable component manifest is
[licenses/third_party/manifest.json](licenses/third_party/manifest.json), with
full licence texts under [licenses/third_party/licenses/](licenses/third_party/licenses/)
and component notices under [licenses/third_party/notices/](licenses/third_party/notices/).
Pinned download URLs, byte sizes, and SHA-256 digests are in
[THIRD_PARTY_DOWNLOADS.md](THIRD_PARTY_DOWNLOADS.md); the generated package
inventory is in [licenses/NOTICES.md](licenses/NOTICES.md).

## Component attribution table

| Component | Authors / copyright holder | Upstream source + exact revision | Paper / citation | License + text URL | Usage / modifications |
| --- | --- | --- | --- | --- | --- |
| CPython (`python-build-standalone`) | Python Software Foundation; Astral build recipes | https://github.com/astral-sh/python-build-standalone/releases/tag/20260728 (`3.11.15+20260728`) | N/A | PSF-2.0 (`licenses/third_party/licenses/PSF-2.0.txt`) | Unmodified; downloaded at package build time, not committed to git |
| uv | Astral Software Inc. | https://github.com/astral-sh/uv/releases/tag/0.12.0 (`0.12.0`) | N/A | MIT OR Apache-2.0 (`licenses/third_party/licenses/MIT.txt`, `Apache-2.0.txt`) | Unmodified; downloaded at package build time, not committed to git |
| FastAPI | Sebastian Ramirez and contributors | https://github.com/fastapi/fastapi (`0.142.0`) | N/A | MIT (`licenses/third_party/licenses/MIT.txt`) | Unmodified dependency pinned in `pyproject.toml` and `uv.lock` |
| Starlette | Tom Christie and contributors | https://github.com/encode/starlette (`1.10.0`) | N/A | BSD-3-Clause (`licenses/third_party/licenses/BSD-3-Clause.txt`) | Unmodified transitive dependency pinned in `uv.lock` |
| Uvicorn | Tom Christie and contributors | https://github.com/encode/uvicorn (`0.54.0`) | N/A | BSD-3-Clause (`licenses/third_party/licenses/BSD-3-Clause.txt`) | Unmodified dependency pinned in `pyproject.toml` and `uv.lock` |
| Pydantic / pydantic-settings | Samuel Colvin and contributors | https://github.com/pydantic/pydantic (`2.13.5` / `2.15.0`) | N/A | MIT (`licenses/third_party/licenses/MIT.txt`) | Unmodified dependency pinned in `pyproject.toml` and `uv.lock` |
| NumPy | NumPy developers | https://github.com/numpy/numpy (`2.4.6`) | Harris et al., Nature 2020 (https://doi.org/10.1038/s41586-020-2649-2) | BSD-3-Clause (`licenses/third_party/licenses/BSD-3-Clause.txt`) | Unmodified dependency pinned in `pyproject.toml` and `uv.lock` |
| psutil | Giampaolo Rodola and contributors | https://github.com/giampaolo/psutil (`7.2.2`) | N/A | BSD-3-Clause (`licenses/third_party/licenses/BSD-3-Clause.txt`) | Unmodified dependency pinned in `pyproject.toml` and `uv.lock` |
| platformdirs | platformdirs contributors | https://github.com/platformdirs/platformdirs (`4.12.1`) | N/A | MIT (`licenses/third_party/licenses/MIT.txt`) | Unmodified dependency pinned in `pyproject.toml` and `uv.lock` |
| truststore | Seth Michael Larson and contributors | https://github.com/sethmlarson/truststore (`0.10.5`) | N/A | MIT (`licenses/third_party/licenses/MIT.txt`) | Unmodified dependency pinned in `pyproject.toml` and `uv.lock` |
| React / React DOM | Meta Platforms, Inc. and affiliates | https://github.com/facebook/react (`19.3.0`) | N/A | MIT (`licenses/third_party/licenses/MIT.txt`) | Unmodified dependency pinned in `web/package.json` |
| Vite / TypeScript | Vite contributors; Microsoft Corporation | https://github.com/vitejs/vite (`8.3.1`); https://github.com/microsoft/TypeScript (`5.9.3`) | N/A | MIT; Apache-2.0 | Unmodified build dependencies pinned in `web/package.json` |
| Signalsmith Stretch | Geraint Luff / Signalsmith Audio Ltd. (2022) | https://github.com/Signalsmith-Audio/signalsmith-stretch (`a670068d9aeb64913331d5cc29337b19a457a7df`) | N/A | MIT (`web/src/player/stretch/NOTICES-signalsmith.md`) | Unmodified upstream library compiled with original `stretch_wrapper.cpp` into `web/src/player/stretch/dist/` |
| Signalsmith Linear | Signalsmith Audio (2025) | https://github.com/Signalsmith-Audio/linear (tag `0.6.4`, `de55e6a50ffcf6f8f43f649692d94691c7025151`) | N/A | MIT (`web/src/player/stretch/NOTICES-signalsmith.md`) | Unmodified upstream header library compiled with `stretch_wrapper.cpp` into `web/src/player/stretch/dist/` |
| Emscripten (with musl and compiler-rt) | Emscripten authors; Rich Felker et al.; LLVM project | https://emscripten.org/ (`4.0.23`) | N/A | MIT OR NCSA; musl MIT; compiler-rt Apache-2.0 WITH LLVM-exception | Build toolchain only; runtime glue present in compiled `web/src/player/stretch/dist/` artifacts |
| FFmpeg / FFprobe | FFmpeg developers; builds by gyan.dev (Windows) and Martin Riedl (Linux, macOS) | https://ffmpeg.org/ (`9.0.2` / `8.1.2`); https://www.gyan.dev/ffmpeg/builds/; https://ffmpeg.martin-riedl.de/ | N/A | GPL-3.0-or-later (`licenses/third_party/licenses/GPL-3.0-or-later.txt`; note Linux nonfree build below) | Separate executables; never committed to git; see release/download boundaries below |
| Sonic Visualiser / Piper host | Chris Cannam, Queen Mary University of London and contributors | https://github.com/sonic-visualiser/sonic-visualiser/releases/tag/sv_v5.2.1 (`5.2.1`) | Cannam et al., ACM Multimedia 2010 (https://doi.org/10.1145/1873951.1874248) | GPL-2.0-or-later (`licenses/third_party/licenses/GPL-2.0-or-later.txt`) | Unmodified separate executable; downloaded on user consent into local data/storage root, never committed |
| Sonic Annotator | Chris Cannam, Queen Mary University of London and contributors | https://github.com/sonic-visualiser/sonic-annotator/releases/tag/sonic-annotator-1.7 (`1.7`) | Cannam et al., 2010 | GPL-2.0-or-later (`licenses/third_party/licenses/GPL-2.0-or-later.txt`) | Unmodified separate executable; never committed; bundled with source archive in pre-built Windows/macOS releases or downloaded on consent |
| Vamp Plugin SDK | Chris Cannam, Queen Mary University of London and contributors | https://github.com/c4dm/vamp-plugin-sdk (`44c2487763eb248a933e9eff9169cfadee375009`) | N/A | MIT-style permissive (`packaging/bundled-tools/licenses/COPYING-vamp-plugin-sdk.txt`) | Unmodified build dependency for CI-built 64-bit Windows/macOS plugin bundles |
| Vamp Plugin Pack | Queen Mary University of London and plugin authors | https://github.com/vamp-plugins/vamp-plugin-pack/releases/tag/v2.0 (`2.0`) | N/A | AGPL-3.0 pack; individual plugins GPL-2.0-or-later or AGPL-3.0 (`licenses/third_party/licenses/AGPL-3.0-or-later.txt`) | Unmodified separate plugin pack; downloaded on user consent into local data/storage root, never committed |
| NNLS-Chroma / Chordino | Matthias Mauch and contributors | https://github.com/c4dm/nnls-chroma (`4c5f214a75cb354f8d8c933e161377c5b4d83713`) | Mauch & Dixon, ISMIR 2010 | GPL-2.0-or-later (`packaging/bundled-tools/licenses/COPYING-nnls-chroma.txt`) | Unmodified plugin; never committed; built from pinned commit with source archive for Windows/macOS packages |
| QM Vamp Plugins and QM-DSP | Katy Noland, Christian Landone, Matthew Davies, Chris Cannam (QMUL) | https://github.com/c4dm/qm-vamp-plugins (`c918afc070f79489758bb2dab6895972bd82066b`); https://github.com/c4dm/qm-dsp (`e34a3cc188332ed7c33cd9257ef164de5b587191`) | Noland & Sandler 2007; Davies & Plumbley 2007 | GPL-2.0-or-later (`packaging/bundled-tools/licenses/COPYING-qm-vamp-plugins.txt`) | Unmodified plugin; never committed; built from pinned commit with source archive for Windows/macOS packages |
| BeatRoot Vamp Plugin | Simon Dixon | https://code.soundsoftware.ac.uk/projects/beatroot-vamp (pack `2.0`) | Dixon, JNMR 2007 | GPL-2.0-or-later (`licenses/third_party/licenses/GPL-2.0-or-later.txt`) | Unmodified plugin inside Vamp Plugin Pack; never committed |
| Demucs (code and `htdemucs_ft` weights) | Simon Rouard, Francisco Massa, Alexandre Defossez (Meta AI Research) | https://github.com/facebookresearch/demucs/tree/b1ea86542ca11d7695cba4238909f461752283b5 (`4.1.0`) | Rouard et al., ICASSP 2023 (https://arxiv.org/abs/2111.03600) | Code: MIT; weights: research use only (`licenses/third_party/notices/demucs-weights.txt`) | Unmodified; code installed in isolated env, weights downloaded only after consent, never committed or bundled |
| Music-Source-Separation-Training (MSST) and SCNet XL IHF weights | ZFTurbo and contributors; Weinan Tong et al. | https://github.com/ZFTurbo/Music-Source-Separation-Training/releases/tag/v1.0.15 (`v1.0.15`) | Tong et al., ICASSP 2024 (https://arxiv.org/abs/2401.13276) | Code: MIT; weights: no separate weight licence (`licenses/third_party/notices/scnet-weights.txt`) | Unmodified; code installed in isolated env, weights downloaded only after consent, never committed or bundled |
| BS-RoFormer-SW six-stem weights | Wei-Tsung Lu et al.; jarredou; FractalSurfer mirror | https://huggingface.co/FractalSurfer/BS-RoFormer-SW-6stem/tree/2b98254b19bdab07ce225d884ec4aa9dd8aafce1 | Lu et al., ICASSP 2024 (https://arxiv.org/abs/2309.02612) | Unknown upstream weight licence; private use only (`licenses/third_party/notices/bs-roformer-weights.txt`) | Unmodified; downloaded only after explicit consent, never committed or bundled |
| "Eat" (screenshot waveform only) | HoliznaCC0 (OpenGameArt Funk Collection) | https://opengameart.org/content/funk-collection | N/A | CC0 1.0 Public Domain | Audio is not distributed; rendered waveform appears in `assets/screenshot.png` (see `assets/README.md`) |

## Compiled third-party-derived artifacts in this repository

No third-party source tree is modified in this repository. The only compiled
third-party-derived binaries committed in git are the WebAssembly time-stretch
modules under `web/src/player/stretch/dist/`:

- `web/src/player/stretch/dist/stretch-scalar.js` and `stretch-scalar.wasm`
- `web/src/player/stretch/dist/stretch-simd.js` and `stretch-simd.wasm`

Details:

- **Original projects and authors:** Signalsmith Stretch (Copyright (c) 2022
  Geraint Luff / Signalsmith Audio Ltd., commit
  `a670068d9aeb64913331d5cc29337b19a457a7df`, MIT) and Signalsmith Linear
  (Copyright (c) 2025 Signalsmith Audio, tag `0.6.4`, commit
  `de55e6a50ffcf6f8f43f649692d94691c7025151`, MIT), compiled with PALM's
  original `web/src/player/stretch/stretch_wrapper.cpp` using Emscripten 4.0.23
  (MIT/NCSA, with unmodified musl MIT and compiler-rt Apache-2.0 WITH
  LLVM-exception runtime glue).
- **Changes:** None to upstream Signalsmith sources; only the original C ABI
  wrapper `stretch_wrapper.cpp` and build script `build.mjs` are authored here.
- **Rationale:** Pre-compiled modules are committed so any contributor can
  build and test the web UI without installing the Emscripten SDK.
- **Notices preserved at:**
  [web/src/player/stretch/NOTICES-signalsmith.md](web/src/player/stretch/NOTICES-signalsmith.md)
  and [web/src/player/stretch/BUILD.md](web/src/player/stretch/BUILD.md).
- **Reconstruction:** Clone Emscripten 4.0.23, Signalsmith Stretch, and
  Signalsmith Linear at the pinned revisions in
  `web/src/player/stretch/BUILD.md` into the gitignored `third_party/` folder
  and run `node web/src/player/stretch/build.mjs`.

## Media and analysis tools: source checkout vs pre-built releases

No FFmpeg, Sonic Visualiser, Sonic Annotator, or Vamp plugin binary is
committed to git.

- **Source checkout and first-run download path:** `licenses/third_party/manifest.json`
  tracks the user-downloaded media and analysis tools (`ffmpeg-linux-x86_64`,
  `ffprobe-linux-x86_64`, `ffmpeg-macos-arm64`, `ffprobe-macos-arm64`,
  `ffmpeg-windows-x86_64`, `ffprobe-windows-x86_64`, `sonic-annotator`,
  `sonic-visualiser-piper`, `vamp-plugin-pack`). They are fetched only after
  explicit user consent into the ignored local storage/data root and invoked as
  separate subprocesses.
- **Pre-built Windows beta and macOS experimental release packages:** The
  GitHub Actions packaging workflows (`.github/workflows/windows-package.yml`,
  `.github/workflows/macos-package.yml`) stage GPL-compliant FFmpeg/FFprobe
  9.0.2 (Windows gyan.dev essentials; macOS Martin Riedl arm64
  `--enable-gpl --enable-version3`), Sonic Annotator 1.7, and CI-built 64-bit
  QM and NNLS-Chroma Vamp plugins together with their licence texts and
  corresponding source archives (`licenses/bundled-tools/sources/`).
- **Linux FFmpeg nonfree compliance boundary:** The Martin Riedl Linux x86_64
  FFmpeg/FFprobe 9.0.2 build (`1789931100_9.0.2`) is compiled with
  `--enable-nonfree --enable-decklink` and reports that it is *"not legally
  redistributable"* (recorded verbatim in
  [licenses/third_party/notices/ffmpeg-media-licenses.txt](licenses/third_party/notices/ffmpeg-media-licenses.txt)).
  PALM does not redistribute that Linux binary in git or in any public release
  archive; any future Linux package that bundles FFmpeg must use a clean
  GPL-only build with corresponding source.

## Separation model weights

All three separation models (`htdemucs_ft`, `scnet-xl-ihf`, `bs-roformer-sw`)
are equal user choices with no default. Their weights are never committed to
git and never bundled in any release archive. Setup and `make models-install`
display the model's size and licence terms and download weights only after
explicit consent:

- `htdemucs_ft` (Demucs): code is MIT; pretrained weights have no separate
  weight licence and are described by the authors as research use only
  (trained on MUSDB18-HQ).
- `scnet-xl-ihf` (SCNet / MSST): code is MIT; weights are distributed via MSST
  `v1.0.15` with no separate weight licence (research use).
- `bs-roformer-sw`: mirrored without a declared upstream weight licence; treat
  as private use only and do not redistribute.

## Unmodified dependencies

Python and JavaScript dependencies are declared in `pyproject.toml`, `uv.lock`,
`analysis/envs/*/uv.lock`, `analysis-models/uv.lock`, `package.json`, and
`web/package.json`. Install them from their official package registries using
`uv sync` and `pnpm install`; no upstream package trees are copied into git.

## Copyright and license compliance

- **Original repository code:** Copyright (c) 2026 ThomasTZh, MIT License (see
  [LICENSE](LICENSE) for the exact scope of covered files).
- **Upstream notices and licence texts preserved at:**
  `licenses/third_party/licenses/`, `licenses/third_party/notices/`,
  `packaging/bundled-tools/licenses/`, `web/src/panels/setup/licences/`, and
  `web/src/player/stretch/NOTICES-signalsmith.md`.
- **Redistribution limitations:** Do not redistribute separation model weights
  or the Linux Martin Riedl `--enable-nonfree` FFmpeg build. Any redistribution
  of pre-built packages containing GPL/AGPL tools (FFmpeg, Sonic Annotator,
  Vamp plugins) must preserve their licence texts and corresponding source
  archives.
