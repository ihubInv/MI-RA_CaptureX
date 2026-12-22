"""Configuration: config/settings.yaml, config/cameras.yaml and config/boards/*.yaml.

Environment variables (never committed):
  VRCS_CONFIG_DIR      folder holding settings.yaml, cameras.yaml, boards/
  VRCS_CAMERAS_FILE    alternative inventory file (e.g. cameras.sim.yaml)
  VRCS_DATA_ROOT       root for calibration_data/ and calibration_profiles/
  VRCS_DATABASE_URL    SQLAlchemy URL (postgresql+psycopg2://... in production)
  VRCS_JWT_SECRET      token signing secret
  VRCS_GIT_COMMIT      commit recorded in job manifests when .git is not present

For local runs they can live in vrcs/.env (gitignored; see .env.example).
Variables already set in the environment take precedence over the file.
VRCS_ENV_FILE points at another file; set it to an empty string to skip it.
"""

from __future__ import annotations

import copy
import os
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def load_env_file(path: Optional[Path] = None) -> None:
    """Read KEY=VALUE lines into os.environ without overriding what is already set."""
    if path is None:
        name = os.environ.get("VRCS_ENV_FILE")
        if name == "":
            return
        path = Path(name) if name else REPO_ROOT / ".env"
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


load_env_file()


def config_dir() -> Path:
    return Path(os.environ.get("VRCS_CONFIG_DIR", REPO_ROOT / "config"))


def data_root() -> Path:
    return Path(os.environ.get("VRCS_DATA_ROOT", REPO_ROOT))


def _deep_merge(a: Dict[str, Any], b: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(a)
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


DEFAULTS: Dict[str, Any] = {
    "polling": {"interval_s": 10, "timeout_s": 2, "fail_count": 3, "ping_method": "auto", "use_camera_websocket": False},
    "calibration": {"min_corners": 12, "outlier_factor": 3.0, "huber_px": 1.5, "dist_model": "opencv5", "detect_downscale": 0.5, "ba_max_nfev": 200,
                    "pose_graph": True},
    "acquisition": {"blur_percentile": 20, "max_clipped_fraction": 0.02, "min_tilt_spread_deg": 15, "duplicate_deg": 2.0, "duplicate_frac_width": 0.02},
    "world": {"up": "+Z", "units": "m", "volume_mm": [4000, 4000, 2500],
              "reference_board_pose": {"position_m": [0.0, 0.0, 0.0], "rotation_deg": [0.0, 0.0, 0.0]}},
    "monitoring": {
        "thresholds": {"stable_mm": 1.0, "moved_mm": 3.0, "stable_deg": 0.05, "moved_deg": 0.20},
        "per_camera_thresholds": {},
        "optics_tolerance": {"focus_normalised": 0.005, "zoom_mm": 0.5},
        "reproj_jump_factor": 2.0,
        "target_misplaced_min_fraction": 0.5,
        "max_observation_px": 2.0,
        "verification_overdue_days": 7,
    },
    "auth": {"token_hours": 12},
    "sync": {
        "require_genlock": True,
        "require_shared_timecode": True,
        "max_timecode_offset_frames": 1,
        "block_unsynced_record": True,
        "flash_min_rise": 4.0,
        "flash_min_score": 8.0,
        "flash_search_seconds": 60,
        "software_sync": True,
        "clock_measure_seconds": 1.0,
        "max_clock_uncertainty_ms": 8.0,
        "uniform_stream_state": True,  # record_timing.py: same live-stream state on every camera before Record
        "align_stop": True,  # time Stop so streaming cameras end on the same whole second
    },
    "live": {
        "server_ip": None,  # address the cameras push to; default: cameras.yaml network.workstation_ip
        "rtmp_port": 1935,
        "webrtc_port": 8889,
        "hls_port": 8888,
        "mediamtx_api": "http://127.0.0.1:9997",
        "mediamtx_exe": "tools/mediamtx/mediamtx.exe",
        "mediamtx_config": "config/mediamtx.yml",
        "autostart_mediamtx": True,
    },
    "live_capture": {
        "still_seconds": 0.6,
        "still_threshold": 1.5,
        "move_threshold": 4.0,
        "auto_interval_s": 2.0,
        "min_cameras_with_board": 1,
        "min_corners": 12,
        "ring": 4,
        "decode_fps": 15.0,
        "hwaccel": "d3d11va",
    },
    "spatial": {
        "update": {"statuses": ["moved"], "min_targets": 2, "max_reproj_px": 1.5, "min_anchor_cameras": 2},
        "live_check": {"frames": 5, "fps": 2.0, "timeout_s": 25, "reference_targets": []},
        "watch": {"enabled": False, "interval_min": 30, "auto_draft": True},
        "min_separation_mm": 50,
    },
    "paths": {"data_root": "calibration_data", "profiles_root": "calibration_profiles"},
}


@lru_cache(maxsize=1)
def settings() -> Dict[str, Any]:
    p = config_dir() / "settings.yaml"
    user: Dict[str, Any] = {}
    if p.exists():
        with open(p, "r", encoding="utf-8") as f:
            user = yaml.safe_load(f) or {}
    return _deep_merge(DEFAULTS, user)


@dataclass
class CameraConfig:
    id: str
    ip: str
    mount_label: str = ""
    model: str = "Blackmagic PYXIS 6K"
    serial: str = ""
    lens_model: str = ""
    focal_mm: Optional[float] = None
    api_base: Optional[str] = None  # override for the simulator; normally http://<ip>/control/api/v1
    mac: str = ""  # identifies the body on the network (set by rig setup)

    @property
    def base_url(self) -> str:
        return self.api_base or f"http://{self.ip}/control/api/v1"


@dataclass
class Inventory:
    cameras: List[CameraConfig]
    network: Dict[str, Any] = field(default_factory=dict)

    def get(self, cam_id: str) -> CameraConfig:
        for c in self.cameras:
            if c.id == cam_id:
                return c
        raise KeyError(cam_id)


def inventory_path() -> Path:
    env = os.environ.get("VRCS_CAMERAS_FILE")
    return Path(env) if env else config_dir() / "cameras.yaml"


def load_inventory(path: Optional[Path] = None) -> Inventory:
    """FR-01: camera inventory from cameras.yaml, validated."""
    if path is None:
        path = inventory_path()
    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    cams: List[CameraConfig] = []
    for c in raw.get("cameras", []):
        lens = c.get("lens") or {}
        cams.append(
            CameraConfig(
                id=str(c["id"]),
                ip=str(c.get("ip", "")),
                mount_label=str(c.get("mount_label", "")),
                model=str(c.get("model", "Blackmagic PYXIS 6K")),
                serial=str(c.get("serial", "")),
                lens_model=str(lens.get("model", "")),
                focal_mm=lens.get("focal_mm"),
                api_base=c.get("api_base"),
                mac=str(c.get("mac", "") or ""),
            )
        )
    ids = [c.id for c in cams]
    if len(set(ids)) != len(ids):
        raise ValueError(f"duplicate camera ids in {path}")
    ips = [c.ip for c in cams if c.ip and not c.api_base]
    if len(set(ips)) != len(ips):
        raise ValueError(f"duplicate camera IPs in {path}")
    return Inventory(cams, raw.get("network", {}))


def board_files() -> Dict[str, Path]:
    d = config_dir() / "boards"
    return {p.stem: p for p in sorted(d.glob("*.yaml"))} if d.exists() else {}


def git_commit() -> str:
    """Software version recorded with every job and profile (NFR-09)."""
    env = os.environ.get("VRCS_GIT_COMMIT")
    if env:
        return env
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True, timeout=5, check=False
        )
        sha = out.stdout.strip()
        if sha:
            dirty = subprocess.run(["git", "status", "--porcelain"], cwd=REPO_ROOT, capture_output=True, text=True, timeout=5)
            return sha + ("-dirty" if dirty.stdout.strip() else "")
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


INVENTORY_HEADER = """\
# Camera inventory (FR-01). Written by Rig setup in MI-RA CaptureX; editing by hand is fine too.
# `mac` identifies each camera body on the network; mount labels, serials and lenses are kept on save.
# Synced to the `cameras` table on API start-up, on save from Rig setup, and by `vrcs inventory-sync`.
"""


def save_inventory(cameras: List[Dict[str, Any]], network: Dict[str, Any], path: Optional[Path] = None) -> Path:
    """Write cameras.yaml from rig setup: [{id, ip, mac?}] plus network {workstation_ip, subnet_mask}.

    Fields setup does not edit (mount_label, model, serial, lens, api_base) are kept from the current
    file for the same camera id. The previous file is copied to config/backups/ first. Returns the backup.
    """
    import datetime as _dt
    import shutil as _sh

    path = path or inventory_path()
    old: Dict[str, Any] = {}
    if path.exists():
        with open(path, "r", encoding="utf-8") as f:
            old = yaml.safe_load(f) or {}
    prev = {str(c.get("id")): c for c in old.get("cameras", []) or []}
    rows = []
    for c in cameras:
        p = dict(prev.get(c["id"], {}))
        row: Dict[str, Any] = {"id": c["id"], "ip": c["ip"]}
        if c.get("mac") or p.get("mac"):
            row["mac"] = c.get("mac") or p.get("mac")
        row["mount_label"] = p.get("mount_label", "")
        row["model"] = c.get("model") or p.get("model", "Blackmagic PYXIS 6K")
        for k in ("serial", "lens", "api_base"):
            if p.get(k) not in (None, ""):
                row[k] = p[k]
        if "lens" not in row:
            row["lens"] = {"model": "<lens>", "focal_mm": 35}
        rows.append(row)
    net = dict(old.get("network") or {})
    net.update({k: v for k, v in network.items() if v})
    backup = path.parent / "backups" / f"{path.stem}_{_dt.datetime.now().strftime('%Y%m%d_%H%M%S')}{path.suffix}"
    if path.exists():
        backup.parent.mkdir(parents=True, exist_ok=True)
        _sh.copy2(path, backup)
    body = yaml.safe_dump({"network": net, "cameras": rows}, sort_keys=False, default_flow_style=None, width=200, allow_unicode=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(INVENTORY_HEADER + body, encoding="utf-8")
    try:
        load_inventory(tmp)  # validate before replacing (duplicate ids / IPs raise)
    except Exception:
        tmp.unlink()
        raise
    os.replace(tmp, path)
    return backup
