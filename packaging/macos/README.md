# macOS Apple Silicon experimental app

`scripts/package_macos.py` builds the unsigned `PALM.app` (targeting Apple
Silicon, macOS 12 Monterey or newer) from pinned standalone CPython 3.11.15
arm64 and uv 0.12.0 archives. Build on macOS for a native app, or on POSIX for
cross-installed arm64 wheels:

```sh
pnpm install
pnpm build
python -m pip install uv==0.12.0
python scripts/package_macos.py --online
python scripts/package_macos.py --check
python scripts/package_macos.py --online --dmg   # macOS only: hdiutil
```

The DMG is a conventional drag-to-Applications disk image: it contains
`PALM.app` and an `Applications` symlink. Drag the app onto the link, then
eject the disk image. The ZIP contains the same `PALM.app` with `Contents/MacOS/palm`, `Info.plist`,
`Contents/Resources/app` (embedded Python, `bin/palm`, `bin/uv`, web UI,
analysis workers/registry, `cpu-macos`/`msst-macos` definitions, scripts,
licences, hashed runtime requirements, and the bundled tools under `tools/`
described below). It contains no model weights, PyTorch inference environments,
or test/audio sources.
No signing, notarization, `.pkg` installer or notarization claim is part of
this build.

## First launch

The app is unsigned (ad-hoc signed only) and not notarized. On macOS 15
(Sequoia) and newer:

1. Open the DMG and drag `PALM.app` onto **Applications** (or `~/Applications`).
2. Double-click `PALM.app`. When macOS shows the unidentified-developer dialog,
   click **Done**.
3. Open **System Settings > Privacy & Security**, scroll to **Security**, click
   **Open Anyway** next to PALM, authenticate, and click **Open**.
4. After this one-time approval, `PALM.app` launches normally on double-click.

Troubleshooting appendix (optional terminal alternative only if needed):

```sh
xattr -dr com.apple.quarantine /Applications/PALM.app
open /Applications/PALM.app
```

To remove PALM, quit it (click **Quit** or press `Cmd+Q`) and move `PALM.app`
to the Trash; projects, models and tools remain in
`~/Library/Application Support/palm` unless you delete that data root
separately. Do not claim the app is Developer ID signed or notarized. The
native Mach-O launcher (`palm_launcher.c`) sets
`PALM_DATA_DIR="$HOME/Library/Application Support/palm"` unless it is already
set, strips LaunchServices `-psn_*` flags, clears host Tcl/Tk overrides, and
starts the control window with no Terminal.app window. `--status` and `--stop`
pass through for recovery only.

FFmpeg/FFprobe 9.0.2, Sonic Annotator 1.7 and the required Vamp dylibs are
bundled under `tools/` with licence/source archives; setup detects them with no
download or UAC. Only the CPU runtime and selected model are downloaded after
consent. No models, environments or test audio are bundled.
