# Windows x64 no-terminal acceptance kit

Status: **PASS on the owner's Windows laptop**. The owner exercised the
installer and portable launch, the licence/setup flow, bundled analysis,
separation, and uninstall data preservation. The checklist remains as the
reproduction procedure; detailed screenshots/logs are not published with the
release.

This kit tests the native **`PALM.exe` control window** from the unsigned
Windows x64 beta. Two delivery options are supported and either may be used:

- `PALM-0.1.0-dev-windows-x86_64-installer.exe`: Inno Setup installer. The
  default all-users install goes to `C:\Program Files\PALM` and asks for
  elevation (UAC consent). The install-mode dialog or `/CURRENTUSER` selects a
  per-user, no-admin install under `%LOCALAPPDATA%\Programs\PALM`.
- `PALM-0.1.0-dev-windows-x86_64.zip`: portable ZIP, extracted under the user
  profile with no administrator shell.

Do not use a command prompt, `palm.cmd`, an administrator shell for the app
itself, or a machine-wide PATH change. The installer's own elevation prompt is
expected only for the default all-users mode. The app must be usable entirely
from the control window and the browser.

## Artifact

Use the Windows artifacts supplied with this kit:

```text
PALM-0.1.0-dev-windows-x86_64-installer.exe
PALM-0.1.0-dev-windows-x86_64.zip
```

Record the exact filenames, byte sizes and the SHA-256 values published with the
artifacts. Do not continue if a size differs. The artifacts are unsigned and may
trigger SmartScreen; no signing claim is made.

## 1. Host record

Use Windows Settings and Task Manager only. Save screenshots and notes as
`evidence/01-host/`.

- Settings > System > About: Windows edition, version, build, processor and
  installed RAM.
- Task Manager > Performance > CPU: model, cores, logical processors and base
  speed.
- Browser Help/About: exact Chrome and Firefox versions.
- System Information or the laptop label: manufacturer and model.
- Note the GPU, but do not expect CUDA. The Windows beta is CPU only.

Record the artifact name, size and SHA-256 exactly as supplied. No terminal
command is required for this kit.

## 2. Install or extract

Choose **one** mode, record it in `evidence/01-host/install-mode.txt`, and use
that mode for the rest of the run.

### 2A. Installer, default all-users mode (elevation expected)

1. Double-click `PALM-0.1.0-dev-windows-x86_64-installer.exe`.
2. On the install-mode page choose **Install for all users** (the default).
3. Accept the generated licence page (PALM plus bundled FFmpeg/FFprobe, Sonic
   Annotator and Vamp licenses). Installation must not continue unless the
   terms are accepted.
4. Confirm the Windows UAC consent prompt appears, then complete the wizard.
5. Confirm the app folder is `C:\Program Files\PALM`, the All Users Start
   Menu shortcut exists, and **Installed apps** shows a PALM uninstall entry.

### 2B. Installer, per-user override (no admin)

1. Start the installer and choose **Install for me only** on the install-mode
   page (the command-line equivalent is `PALM-...-installer.exe /CURRENTUSER`).
2. Accept the licence page and finish.
3. Confirm no UAC prompt appears, the app folder is
   `%LOCALAPPDATA%\Programs\PALM`, and the shortcut and uninstall entry are
   per-user.

### 2C. Portable ZIP (no admin)

1. In File Explorer, open the downloaded ZIP.
2. Extract it under the user profile, for example:

   ```text
   %LOCALAPPDATA%\Programs\PALM
   ```

3. If Windows marks the ZIP as blocked, use the file's Properties > Unblock
   before extracting. Record whether SmartScreen or Unblock appeared.

Record the install/extract folder and confirm that `PALM.exe` is at its root
(or in the installer's `Program Files` folder). Do not edit or replace
`PALM.exe`.

## 3. Start the control window

Double-click **`PALM.exe`** in the extracted folder.

Expected:

- no console window appears;
- the PALM control window appears with a status such as
  `Running at http://127.0.0.1:<port>`;
- the window shows the data root (`Data: ...`);
- the browser opens the same loopback URL;
- buttons are visible: **Open browser**, **View logs**, **Quit**,
  **Check for updates**.

If Windows SmartScreen appears, choose **More info** > **Run anyway**. Record
whether SmartScreen appeared. If no control window appears, capture the exact
message and stop; do not fall back to a terminal.

Save `evidence/02-control/launch.png` and record the URL and data root shown in
the control window. Closing only the browser must not stop the server; verify
that the control window still says Running.

## 4. Licence review and consent

In the browser setup page, review the **Before downloading** summary before
installing anything. It must list every downloadable component with its
version, licence, source link, size and Required/Optional state, including:

- bundled FFmpeg/FFprobe, Sonic Annotator and the Vamp plugin pack, with
  licence/source links;
- the CPU inference environment;
- the Demucs model.

The bundled tools need no download, UAC or GUI plugin install.

Open at least one licence and one Source link for each group and confirm they
open in a new tab. Record the listed components, sizes and licence names in
`evidence/03-licences/summary.txt`; screenshot the full summary and the full
licence text.

Accept the group licences required by the page:

- CPU environment;
- Demucs model.

Do not accept a licence whose text you have not reviewed. The
**Install recommended setup** button must become enabled only after the
required consents. Record its exact state before and after consent.

## 5. Recommended setup, bundled tools and Windows analysis

Press **Install recommended setup** and follow the visible steps:

1. CPU environment.
2. Demucs model.

Expected:

- FFmpeg/FFprobe, Sonic Annotator and the 64-bit Vamp plugins are bundled under
  the app's `tools/` directory. The setup screen lists them as installed with
  licence/source links; no download, UAC, GUI pack or manual DLL copy occurs.
- CPU is selected; CUDA must not be offered as a working Windows choice.
- Demucs is visibly selected in the model cards while all model cards remain
  editable.
- The progress stage and completion message are recorded for each available
  step.

Save screenshots of each step and the final setup state in
`evidence/04-setup/`. If a step fails, save the exact error and its Retry or
Open setup action; do not skip the step and do not use a terminal workaround.

After setup, confirm in the setup page that bundled tools, CPU environment and
Demucs show installed/ready.

## 6. Import, playback, separation and analysis

Import a short local recording you own (5 to 30 seconds). Use the normal
import, playback, Analyse and Separate actions. Record:

- import succeeds and the duration is shown;
- playback, speed, pitch, loop and metronome work;
- analysis returns key, BPM, chords and bars from bundled Sonic/Vamp;
- separation returns stem lanes and at least one stem plays;
- no UAC, administrator or manual-DLL workaround appears.

Screenshot the result in `evidence/05-analysis/`.

## 7. Short CPU separation

Select the installed Demucs model in the mixer and separate the same short
recording. Record:

- the model is selectable without reopening or reloading the app;
- progress stages and completion;
- drums, bass, other and vocals appear as stem lanes;
- playback of at least one stem works;
- elapsed wall time and any memory warning.

Save screenshots and the **View logs** tail in `evidence/06-separation/`. A
failure must include the exact error, model id, duration and whether the
control window remained usable.

## 8. Browser playback

Test both **Chrome** and **Firefox** at the control window's URL. For each:

- the library loads and a project opens;
- Play starts audio and the position advances;
- 0.5x and 1.5x change speed while pitch remains usable;
- metronome and count-in are audible;
- a selected section loops;
- closing only the browser tab leaves the control window and server running
  (reopen the URL to confirm).

Save one screenshot per browser in `evidence/07-browser/` and state whether
audio was actually audible. A moving position alone is not proof of
audibility.

## 9. Control-window quit, update check and OS removal

Use **`PALM.exe`**, not a terminal.

### Quit

Click **Quit** in the control window. Expected: the window closes, the server
stops, and the browser URL no longer responds. The default data folder and its
logs remain. Relaunch `PALM.exe` and confirm the library still opens with the
same data root; then quit again for the update check.

Save screenshots and note the result in `evidence/08-control/quit.txt`.

### Check for updates

Relaunch `PALM.exe`, wait for Running, and click **Check for updates**. Expected:
the matching release/download page opens in the browser with instructions.
PALM does not download or replace itself. Record the URL and exact detail text;
a metadata error is a FAIL. Save `evidence/08-control/update-check.png`.

### Removal (OS-level)

Quit PALM, then remove the app with Windows Installed apps (installed build) or
File Explorer (portable ZIP). Do not delete `%LOCALAPPDATA%\palm`; it contains
practice data, models and tools. There is no custom Uninstall button/helper.

For the installed build, the interactive uninstaller offers app-only (default,
keeps data) or also deleting the default `%LOCALAPPDATA%\palm`. Test the
app-only path in the normal run. The delete-data branch is a separate manual
step: create a marker under `%LOCALAPPDATA%\palm`, run the uninstaller, choose
No, and confirm only that default root is removed. A custom `PALM_DATA_DIR` or
`--data-dir` is never removed automatically. Record the exact prompt and result.

## 10. Evidence and logs

The control window's **View logs** button exposes the server log. The data root
shown in the window (normally `%LOCALAPPDATA%\palm`) contains:

```text
logs\launcher.log
logs\server.log
run\server.json
setup.json
```

Copy or screenshot the relevant logs before removal. Do not send audio you
do not own and remove personal names or paths from screenshots.

Expected evidence folder:

```text
evidence\windows-beta\
  01-host\
  02-control\launch.png
  03-licences\summary.txt
  04-setup\
  05-analysis\
  06-separation\
  07-browser\
  08-control\quit.txt
  08-control\update-check.png
  08-control/removal.png
  checklist.md
  artifact.txt
```

## 11. Checklist

Mark PASS, FAIL or BLOCKED with the evidence filename:

- [ ] Artifact sizes/SHA-256 recorded; the chosen install mode is recorded
      (all-users installer with UAC, per-user installer without admin, or ZIP
      extraction under the user profile).
- [ ] All-users installer: UAC consent appeared, the app is under
      `C:\Program Files\PALM`, All Users shortcuts exist and the uninstall
      entry is per-machine.
- [ ] Per-user installer: no UAC/elevation appeared, the app is under
      `%LOCALAPPDATA%\Programs\PALM`, and the shortcut/uninstall entry are
      per-user.
- [ ] `PALM.exe` opens the control window with no console; the browser opens.
- [ ] Licence summary lists every component with licence, source, size and
      Required/Optional; group consents gate installation.
- [ ] Setup reports bundled FFmpeg/Sonic/Vamp ready with no download/UAC.
- [ ] Bundled tools and licence/source links are visible.
- [ ] Analysis returns key, BPM, chords and beats; no admin/manual-DLL path.
- [ ] Import, playback and separation work.
- [ ] Separation returns the expected stem lanes and at least one stem plays.
- [ ] Chrome playback passes play/speed/metronome/loop.
- [ ] Firefox playback passes play/speed/metronome/loop.
- [ ] Closing the browser alone leaves the control window/server running.
- [ ] Control-window Quit stops the server and preserves data.
- [ ] Check for updates opens the release/download page with instructions.
- [ ] Licence page appears before installation and blocks progress until
      accepted; it lists PALM and the bundled FFmpeg/FFprobe, Sonic Annotator
      and Vamp licenses with corresponding-source offers.
- [ ] Uninstaller offers **Remove PALM only** (default), **Remove PALM and all
      user data** and **Cancel**; Cancel aborts, app-only keeps
      `%LOCALAPPDATA%\palm`, and full removal deletes it only after that
      choice.
- [ ] OS-level removal (File Explorer/Installed apps) removes the app and keeps
      the data root; no custom Uninstall button is expected.
- [ ] No terminal, `palm.cmd`, manual FFmpeg install or manual DLL copy was
      required.

## 12. Failure reporting

For every failure record:

1. Step number and the exact control-window/browser text.
2. The full error, button state and whether the app stayed responsive.
3. Screenshots of the control window, browser and **View logs** tail.
4. Windows edition/build, CPU, RAM, browser versions and artifact SHA-256.
5. Whether SmartScreen, a network retry or any workaround appeared.

Send the evidence to the maintainer through the agreed channel. Keep this
document Status **NOT RUN** and do not claim Windows support until the owner
has run it and supplied the evidence. Wine/CI results are build evidence only,
not Windows laptop acceptance.
