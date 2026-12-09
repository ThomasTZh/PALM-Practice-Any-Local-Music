# Portable package clean-room verification

Portable release assets are built from the committed source and the pinned
Python/uv build manifests (`packaging/build-manifest.toml`,
`packaging/windows/build-manifest.toml`, `packaging/macos/build-manifest.toml`).
The Linux clean-room verification harness is
[packaging/verify-clean-room.sh](verify-clean-room.sh), which extracts the built
tarball into an isolated read-only root (Ubuntu 22.04 container when available,
or a bubblewrap minimal root fallback) and checks:

- `bin/palm --help` exits 0 without system Python or Node on `PATH`.
- `GET /api/health` returns `{"status":"ok",...}`.
- `GET /` returns HTTP 200 with the built UI root (`id="root"`).
- `GET /api/setup/status` returns HTTP 200 in `packaged` mode.
- The extracted application tree stays byte-unchanged during execution and all
  runtime writes stay under the writable data root (`logs/`, `run/`).
- Each published release asset matches its entry in `SHA256SUMS`.

Windows and macOS packages have separate native GitHub Actions packaging
workflows (`.github/workflows/windows-package.yml` and
`.github/workflows/macos-package.yml`) that build the platform archives, run
their package integration suites, check `/api/health`, exercise bundled Sonic
Annotator and Vamp plugin analysis on the deterministic chord fixture, and emit
`SHA256SUMS`.

No separation model weights or PyTorch inference environments are included in
the source tree or in any portable package.
