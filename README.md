# MI-RA CaptureX — Advanced Multimodal Data Capture

Formerly VRCS (Volumetric Rig Calibration and Camera Monitoring System). The Python package,
folders and `VRCS_*` settings keep the `vrcs` name.

Calibration and monitoring for the 16-camera Blackmagic PYXIS 6K volumetric rig
(IIT Mandi iHub Multimodal Lab). Built to *VRCS – Software Design and Development
Specification* (`../Docs/`).

VRCS does four things:

1. **Watches the cameras**: reachability, recording state, lens, timecode, every 10 s (FR-01..04).
2. **Calibrates the rig**: ChArUco intrinsics per camera, then extrinsics for all 16 cameras
   in one world frame, Z up, metres (FR-12..17).
3. **Keeps versioned profiles**: approved profiles are read-only; `MAJOR.MINOR` versions (FR-18..20).
4. **Checks for movement**: a 5-minute verification against the approved baseline, each camera
   marked Stable / Watch / Moved / Optics changed / Not verified with a recommended action (FR-21..27).

## Layout

```
vrcs/
  backend/vrcs/
    calibration/   engine: charuco, intrinsic, graph, bundle_adjustment, world_frame, validation, synthetic
    monitoring/    thresholds, movement, target_misplacement
    camera/        blackmagic_api (REST client), poller, simulator
    acquisition/   sessions, frame_extract, qc
    profiles/      profile documents (spec 10.3), versioning, baseline pointer
    reports/       exporters (JSON, OpenCV YAML, COLMAP), PDF
    db/            SQLAlchemy models, triggers, repository
    jobs/          job runner (thread or Dramatiq), handlers, events
    api/           FastAPI app, routes, auth (JWT roles)
    cli.py         `vrcs` command line
  backend/tests/   unit, synthetic (engine accuracy), integration (simulator, full API workflow)
  backend/migrations/  Alembic
  frontend/        React dashboard
  config/          cameras.yaml, settings.yaml, boards/
  docs/            ADRs, procedures, camera_api/openapi (Blackmagic REST API YAMLs)
  docker-compose.yml
```

## Quick start (development, no Docker)

Python 3.9+ (3.11 in production) and Node 22.

```bash
python -m venv .venv
.venv/Scripts/pip install -e "backend[dev]"      # Linux/macOS: .venv/bin/pip

# Engine on synthetic data: render a 4-camera demo, calibrate, approve, verify.
.venv/Scripts/vrcs demo-data --out demo_data
.venv/Scripts/vrcs create-user admin --role admin --password admin
.venv/Scripts/vrcs demo-run --data demo_data --user admin

# API with 16 simulated cameras
.venv/Scripts/vrcs simulator --port 9000 --write-inventory config/cameras.sim.yaml &
VRCS_CAMERAS_FILE=config/cameras.sim.yaml VRCS_BOOTSTRAP_ADMIN_PASSWORD=admin \
  .venv/Scripts/uvicorn vrcs.api.app:app --port 8000

# Dashboard (proxies /api and /ws to :8000)
cd frontend && npm install && npm run dev        # http://localhost:5173
```

Without `VRCS_DATABASE_URL` the API uses SQLite at `<data_root>/vrcs_dev.sqlite3`.
The same triggers that make approved profiles read-only are installed on SQLite and PostgreSQL.

## Deployment (Docker Compose)

```bash
cp .env.example .env          # set POSTGRES_PASSWORD, VRCS_JWT_SECRET, first-run admin password
docker compose up -d --build  # api (+poller), worker, db (PostgreSQL 16), redis, web (nginx)
```

The API runs `alembic upgrade head` on start. Data (sessions, frames, profiles) lives in
`VRCS_DATA_DIR` (default `./data`), mounted at `/data`. Back up that folder and the `pgdata` volume.

## Environment variables

| Variable | Purpose | Default |
|---|---|---|
| `VRCS_DATABASE_URL` | SQLAlchemy URL | SQLite under data root |
| `VRCS_DATA_ROOT` | sessions, profiles, reports | repo root |
| `VRCS_CONFIG_DIR` | settings.yaml, boards | `config/` |
| `VRCS_CAMERAS_FILE` | camera inventory | `config/cameras.yaml` |
| `VRCS_JWT_SECRET` | token signing (required in production) | random per process |
| `VRCS_BOOTSTRAP_ADMIN_PASSWORD` | create `admin` when no users exist | — |
| `VRCS_JOB_BACKEND` | `thread` or `dramatiq` | `thread` |
| `VRCS_REDIS_URL` | Dramatiq broker and event relay | — |
| `VRCS_POLLER` | `off` disables the camera poller | `on` |
| `VRCS_CORS_ORIGINS` | dev UI origins | `http://localhost:5173` |

## Command line

```
vrcs init-db | create-user | inventory-sync
vrcs session-create | import | extract | detect
vrcs calibrate-intrinsic | calibrate-extrinsic | approve | reject
vrcs verify | export | report
vrcs intrinsic-folder          # engine only, one camera, folder of images
vrcs demo-data | demo-run | simulator
```

`vrcs <command> -h` for options. Every API action also has a CLI path, so the engine can run
when the web stack is down.

## Tests

```bash
cd backend
../.venv/Scripts/python -m pytest              # unit + synthetic + integration (~45 s)
../.venv/Scripts/python -m pytest tests/synthetic --cov=vrcs/calibration --cov=vrcs/monitoring
cd ../frontend && npm test                       # OpenCV→Three.js frame conversion
```

Synthetic tests check the engine against known truth (spec 14.2): 16 cameras, 0.3 px noise →
camera centre error ≈ 0.3 mm, rotation ≈ 0.005°; verification noise floor ≤ 0.7 mm / 0.012°;
injected 2 mm / 5 mm shifts classified Watch / Moved; a shifted target is reported as
*target misplaced*, not as 16 moved cameras. Engine coverage is 86 %.

## Things to know

- **Footage transfer (FR-05)**: the PYXIS REST API lists clips (`GET /clips`) but has no download
  endpoint. Copy media from the card/SSD, or upload through the dashboard; VRCS then imports
  by `CAM_xx` folder names.
- **BRAW**: frame extraction uses FFmpeg, which cannot decode BRAW. Record calibration takes in
  ProRes, or export stills from DaVinci Resolve and import the folder.
- **Verification targets**: each camera needs at least two boards in view for a sub-millimetre
  check (one board seen head-on gives 3–4 mm depth noise). The default target is an 8-face
  tower; boards on one target need distinct `marker_id_offset`s.
- **Selective recalibration** needs every moved camera to share frames with at least two stable
  cameras; otherwise VRCS refuses with `INSUFFICIENT_OVERLAP` and asks for a full recalibration.
- Thresholds (1/3 mm, 0.05/0.20°) are starting values; retune them from five back-to-back
  checks (Monitoring → Tune thresholds, spec 9.2).

## Frame-level sync (spec 6)

- **Before recording:** Cameras → *Frame sync* (or `GET /api/sync`) shows each camera's genlock, timecode input,
  timecode offset in frames, frame rate and shutter. Record refuses an unsynchronised rig; an operator can
  record anyway (logged) for a still-board take. Rules are in `config/settings.yaml` → `sync`.
- **After recording:** extraction matches frame N across cameras automatically: by the clips' start timecode
  when the cameras shared an External timecode, otherwise by one flash every camera saw (fire it in the first
  minute of the take), otherwise not at all. The session shows which method was used and each camera's offset.
  CLI: `vrcs extract --session <id> --sync auto|timecode|flash|none`.
- Only genlock makes the exposures simultaneous; timecode or flash matching alone is accurate to the nearest frame.

### Software sync (no genlock, no timecode hardware)

With `sync.software_sync: true` (default) VRCS measures every camera's own timecode clock
against the PC at **Record** and at **Stop** by timing back-to-back timecode reads (where
each frame tick falls pins the offset to a few ms; start vs stop gives the drift). Each
recording is saved as a take in `calibration_data/takes/`. On extract, `Match: auto` (or
`clock`) finds the take from the clip names / start timecodes and picks, for every
session frame, each camera's nearest frame. The alignment card shows how many ms apart the
chosen exposures are; without genlock that is at most half a frame each way.
Check the rig with `vrcs clock-test`. How to run everything: [RUN.md](RUN.md).
