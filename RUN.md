# Running MI-RA CaptureX on this PC

*MI-RA CaptureX — Advanced Multimodal Data Capture* (internally the code, folders and settings are still called `vrcs`).

Everything below is run from the `vrcs` folder (`Desktop\BlackMagicCamera\vrcs`).
PostgreSQL (database `blackmagic`) must be running; the connection is in `vrcs\.env`.
Your login is in `ADMIN_LOGIN.local.txt` (not shared, ignored by git).

## Normal use: one double-click

Double-click **`start-vrcs.bat`**, wait for `Application startup complete`, then open:

    http://localhost:8000

That one server is the backend *and* the dashboard. Close the window (or Ctrl+C) to stop it.

## Development: auto-reload while editing code

Double-click **`start-dev.bat`**. It opens two windows:

| Window | What | URL |
|---|---|---|
| VRCS backend (dev) | API, restarts when Python files change | http://localhost:8000/api/health |
| VRCS dashboard (dev) | dashboard, updates instantly when React files change | **http://localhost:5173** |

After changing frontend code, run **`build-dashboard.bat`** so `start-vrcs.bat` serves the new version.

## The same by hand (PowerShell)

```powershell
# backend (+ built dashboard) on http://localhost:8000
cd "$HOME\Desktop\BlackMagicCamera\vrcs\backend"
$env:PATH = "C:\ffmpeg;$env:PATH"
..\.venv\Scripts\python.exe -m uvicorn vrcs.api.app:app --host 127.0.0.1 --port 8000

# dashboard dev server on http://localhost:5173 (second window)
cd "$HOME\Desktop\BlackMagicCamera\vrcs\frontend"
npm run dev

# rebuild the dashboard
cd "$HOME\Desktop\BlackMagicCamera\vrcs\frontend"
npm run build
```

To open the dashboard from another PC on the camera network, use `--host 0.0.0.0` instead of
`--host 127.0.0.1` and browse to `http://192.168.50.100:8000` (allow port 8000 in Windows Firewall).

## Useful commands (`vrcs\.venv\Scripts\vrcs.exe`)

```powershell
cd "$HOME\Desktop\BlackMagicCamera\vrcs"
.venv\Scripts\vrcs.exe clock-test                      # software sync: measure every camera's clock against this PC
.venv\Scripts\vrcs.exe clock-test --cameras CAM_01,CAM_02 --repeat 3
.venv\Scripts\vrcs.exe create-user NAME --role operator  # add a login (prints a password)
.venv\Scripts\vrcs.exe --help                            # everything else
```

Backend tests: `cd backend; ..\.venv\Scripts\python.exe -m pytest -q` ·
Dashboard tests: `cd frontend; npm test`

## Live view (Live page)

Open **Live** in the dashboard (or **▶ Live** next to a camera on the Cameras page).

- **Start all** / **▶ Start** points each camera at this PC and starts a 1080p preview stream
  (~6 Mbps each). Recording is not affected. Click a picture to enlarge it, Esc to close.
- The receiver, MediaMTX (`tools\mediamtx\mediamtx.exe`, config `config\mediamtx.yml`), is
  started automatically by `start-vrcs.bat` and keeps running when VRCS stops.
  By hand: `tools\mediamtx\mediamtx.exe config\mediamtx.yml`
- **Stopping:** the camera firmware (10.1) refuses remote stop. Stop a stream with the
  camera's stream button / menu, or switch the camera off and on.
- Windows Firewall must allow `mediamtx.exe` (ports 1935 in from the cameras, 8889 for the browser).

## Calibration capture from the live view (no cards needed)

1. Live page → make sure the cameras are live.
2. **Calibration capture from live view** → choose a session (or **+ New session**) → **Start capture**.
3. Hold the ChArUco board (CHARUCO_A1_V1: 12×9 squares, 60 mm, DICT_5X5_1000) still in each pose.
   **📷 Snap** takes one frame from every camera only when no camera sees motion; **Auto** snaps
   every new still pose by itself.
4. Optional, for frame-level matching of moving scenes: fire one bright flash every camera sees,
   then press **⚡ Measure stream delays** within 10 s.
5. **Stop capture**, open the session: the **Frame match** view shows every snapshot on all
   cameras side by side (corners found, match in ms) → Detect corners → Review QC → Calibration.

Frames are the 1080p preview (H.264), decoded on the GPU (one ffmpeg per camera, ~5 CPU cores
for 16 cameras while capture runs). Calibrations made from them are in 1080p pixels. Full-res
6K footage from cards goes through Import → Extract into the same pipeline.

## Setting up a new server (rig setup)

1. Connect the camera switch to the server PC with a cable. Start `start-vrcs.bat` on the server.
2. On the server PC itself open http://localhost:8000. Before anyone signs in, the sign-in page shows
   **Rig network setup** (only on the server machine; from other computers an admin must sign in and use
   *System > Rig setup*).
3. **Step 1 - This PC:** pick the network port the switch is on, type the static IP (e.g. `192.168.50.100`,
   mask `255.255.255.0`) and press *Set*. Windows asks for administrator permission on the server's screen: click Yes.
4. **Step 2 - Find the cameras:** *Scan for cameras* checks the whole network (about 2-3 s) and shows how many
   cameras are connected, with IP, MAC, model and firmware. Cameras already in the list are recognised by MAC
   (even if their IP changed) or by IP. A camera not found is marked *Not found* (untick it to remove it).
   *Add a camera by IP* checks one address and adds it.
5. **Step 3 - Save:** writes `config\cameras.yaml` (old copy in `config\backups\`) and restarts camera monitoring.
   Mount labels, serials and lenses already in the file are kept.

The cameras' own IPs are set on each camera (menu, or Blackmagic Camera Setup over USB); they must be in the
same network as the server (e.g. `192.168.50.2` - `.254`). For other computers to open the dashboard, start the
server with `start-vrcs.bat lan` and allow TCP port 8000 in Windows Firewall once.

## Fetch a take from the cameras over the network (no SSD removal)

Every camera serves its SSD over the network (Blackmagic Web File Manager, http://192.168.50.x/).
Next to each BRAW clip it writes an H.264 1080p proxy (Proxy/<clip>.mp4) with the same frames and timecode.

1. Record with **Record** in VRCS, then press **Stop**. Never fetch while the cameras are recording.
2. On the Sessions page, open the session and go to **Fetch a take from the cameras**:
   - **Check cameras** shows the size and download time per camera (all 16 cameras share about 105 MB/s);
   - **Fetch proxies & match** downloads the 16 proxies (a 10 s take is about 190 MB, about 6 s) and
     extracts frames matched by the measured clocks;
   - **Download BRAW** saves the 6K originals to `vrcs\footage\<take>\CAM_xx\` (a 10 s take is
     about 21 GB, about 3.5 min). Render them in Resolve, then use the folder import below.
3. A broken download resumes where it stopped when you press the button again.

Note: the camera's file manager has no password and allows deleting files. Keep the rig network private.

## Full-resolution frames from the SSDs (take import)

Frames are matched automatically; only the files have to reach the PC.

1. Record with **Record** in VRCS (Cameras page). Only those takes carry the clock
   measurements that match frames without genlock.
2. Copy every camera's SSD into one folder, in any layout, for example
   `D:\VRCS footage\2026-12-17\SSD_01\...`. File names must stay as the camera wrote them.
3. BRAW cannot be decoded by VRCS. In DaVinci Resolve, go to Deliver → **Individual clips**,
   choose QuickTime ProRes 422 HQ (or MP4 H.265) and set **File name: use source name**.
   Render into the same folder. A Resolve suffix such as `_1` is fine.
4. Open the session on the Sessions page → **Import a VRCS take from the SSDs**:
   - enter the folder;
   - press **Find takes**. Each take shows one chip per camera: ✓ ready, ◐ BRAW only, or — not found;
   - press **Import & match frames**.
5. VRCS copies each camera's file of that take to `raw/CAM_xx/` and extracts frame N from
   every camera, matched by the measured clocks (±0.6 ms clock, shutters up to ±16 ms apart
   without genlock). Then run Detect corners as usual.

How the files are matched:
- by the clip name the camera reported at Stop;
- for renamed files, by the start timecode in the file.

If a render carries the Resolve timeline timecode (01:00:00:00), VRCS uses the camera's own start timecode instead.
