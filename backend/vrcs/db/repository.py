"""Database operations and the profile rules (spec 9.5, 10.2).

* Exactly one rig profile is approved (active) at a time.
* A recalibration always creates a new draft. Approving it supersedes the
  old baseline, which is never deleted or changed.
* Every approval, override and config change goes to audit_log.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import os
import uuid
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import numpy as np
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..calibration.camera_model import Intrinsics
from ..calibration.charuco import BoardSpec
from ..config import CameraConfig, Inventory
from ..monitoring.movement import BaselineCamera
from ..profiles import document as pdoc
from . import models as m

ROLES = ["viewer", "operator", "approver", "admin"]


class DomainError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, details: Optional[dict] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details or {}


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


# -- users and audit -----------------------------------------------------------
def hash_password(pw: str, salt: Optional[bytes] = None) -> str:
    salt = salt or os.urandom(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 200_000)
    return f"pbkdf2_sha256$200000${salt.hex()}${h.hex()}"


def check_password(pw: str, stored: str) -> bool:
    try:
        _algo, iters, salt, h = stored.split("$")
    except ValueError:
        return False
    calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), int(iters))
    return hmac.compare_digest(calc.hex(), h)


def create_user(s: Session, name: str, role: str, password: str) -> m.User:
    if role not in ROLES:
        raise DomainError("BAD_ROLE", f"role must be one of {', '.join(ROLES)}")
    if s.scalar(select(m.User).where(m.User.name == name)):
        raise DomainError("USER_EXISTS", f"user {name!r} already exists", 409)
    u = m.User(name=name, role=role, password_hash=hash_password(password))
    s.add(u)
    s.flush()
    return u


def authenticate(s: Session, name: str, password: str) -> Optional[m.User]:
    u = s.scalar(select(m.User).where(m.User.name == name, m.User.active.is_(True)))
    return u if u and check_password(password, u.password_hash) else None


def audit(s: Session, user_id: Optional[int], action: str, entity: str, entity_id: Any, before: Any = None, after: Any = None) -> None:
    """Append to the audit log. Short columns are clipped so logging can never fail the action itself."""
    s.add(m.AuditLog(user_id=user_id, action=action[:64], entity=entity[:64], entity_id=_clip(str(entity_id), 64), before=before, after=after))


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 3] + "..."


def user_name(s: Session, uid: Optional[int]) -> Optional[str]:
    if uid is None:
        return None
    u = s.get(m.User, uid)
    return u.name if u else None


# -- cameras -------------------------------------------------------------------
CAMERA_FIELDS = ("serial", "model", "ip", "mount_label", "lens_model", "focal_mm")


def camera_dict(c: m.Camera) -> Dict[str, Any]:
    return {k: getattr(c, k) for k in ("id", "active", *CAMERA_FIELDS)}


def sync_inventory(s: Session, inv: Inventory, user_id: Optional[int] = None) -> Dict[str, List[str]]:
    """FR-01: cameras.yaml -> cameras table. A body swap (serial change) is logged."""
    seen = set()
    added, changed = [], []
    for c in inv.cameras:
        seen.add(c.id)
        row = s.get(m.Camera, c.id)
        new = {"serial": c.serial, "model": c.model, "ip": c.ip, "mount_label": c.mount_label, "lens_model": c.lens_model, "focal_mm": c.focal_mm}
        if row is None:
            s.add(m.Camera(id=c.id, active=True, **new))
            added.append(c.id)
            audit(s, user_id, "camera_added", "camera", c.id, None, new)
            continue
        before = camera_dict(row)
        diff = {k: v for k, v in new.items() if v not in (None, "") and getattr(row, k) != v}
        if diff or not row.active:
            for k, v in diff.items():
                setattr(row, k, v)
            row.active = True
            changed.append(c.id)
            action = "camera_body_swap" if "serial" in diff and before["serial"] else "camera_updated"
            audit(s, user_id, action, "camera", c.id, before, camera_dict(row))
    for row in s.scalars(select(m.Camera).where(m.Camera.id.notin_(seen), m.Camera.active.is_(True))):
        row.active = False
        changed.append(row.id)
        audit(s, user_id, "camera_deactivated", "camera", row.id)
    return {"added": added, "changed": changed}


def record_status(s: Session, st: Mapping[str, Any]) -> m.CameraStatus:
    row = m.CameraStatus(
        camera_id=st["camera_id"],
        ts=dt.datetime.fromtimestamp(st["ts"], dt.timezone.utc),
        state=st["state"],
        firmware=st.get("firmware"),
        focus=st.get("focus"),
        zoom=st.get("zoom"),
        iris=st.get("iris"),
        recording=st.get("recording"),
        latency_ms=st.get("latency_ms"),
        optics_changed=bool(st.get("optics_changed")),
        detail={k: st.get(k) for k in ("codec", "resolution", "frame_rate", "timecode", "reference_locked", "optics_reasons", "ping_ok")},
    )
    s.add(row)
    return row


def prune_status(s: Session, days: int = 30) -> int:
    cutoff = now() - dt.timedelta(days=days)
    r = s.execute(delete(m.CameraStatus).where(m.CameraStatus.ts < cutoff))
    return int(r.rowcount or 0)


def status_dict(r: m.CameraStatus) -> Dict[str, Any]:
    d = {
        "camera_id": r.camera_id,
        "ts": r.ts.isoformat() if r.ts else None,
        "state": r.state,
        "firmware": r.firmware,
        "focus": r.focus,
        "zoom": r.zoom,
        "iris": r.iris,
        "recording": r.recording,
        "latency_ms": r.latency_ms,
        "optics_changed": r.optics_changed,
    }
    d.update(r.detail or {})
    return d


def latest_status(s: Session) -> Dict[str, Dict[str, Any]]:
    sub = select(m.CameraStatus.camera_id, func.max(m.CameraStatus.id).label("mid")).group_by(m.CameraStatus.camera_id).subquery()
    rows = s.scalars(select(m.CameraStatus).join(sub, m.CameraStatus.id == sub.c.mid))
    return {r.camera_id: status_dict(r) for r in rows}


def status_history(s: Session, cam: str, limit: int = 500) -> List[Dict[str, Any]]:
    rows = s.scalars(select(m.CameraStatus).where(m.CameraStatus.camera_id == cam).order_by(m.CameraStatus.id.desc()).limit(limit))
    return [status_dict(r) for r in rows]


# -- boards --------------------------------------------------------------------
def board_row_from_spec(s: Session, spec: BoardSpec) -> m.Board:
    """Register a board; a changed measurement creates a new version, never an edit (FR-10)."""
    rows = list(s.scalars(select(m.Board).where(m.Board.board_key == spec.board_id).order_by(m.Board.version)))
    for r in rows:
        if (r.squares_x, r.squares_y, r.square_mm, r.marker_mm, r.dictionary, r.marker_id_offset) == (
            spec.squares_x, spec.squares_y, spec.square_mm, spec.marker_mm, spec.dictionary, spec.marker_id_offset
        ):
            return r
    row = m.Board(
        board_key=spec.board_id,
        version=(rows[-1].version + 1) if rows else 1,
        squares_x=spec.squares_x,
        squares_y=spec.squares_y,
        square_mm=spec.square_mm,
        marker_mm=spec.marker_mm,
        dictionary=spec.dictionary,
        marker_id_offset=spec.marker_id_offset,
        material=spec.material,
        measured_on=spec.measured_on or None,
        measured_by=spec.measured_by or None,
    )
    s.add(row)
    s.flush()
    return row


def board_spec(b: m.Board) -> BoardSpec:
    return BoardSpec(
        b.board_key, b.squares_x, b.squares_y, b.square_mm, b.marker_mm, b.dictionary,
        version=b.version, marker_id_offset=b.marker_id_offset, material=b.material or "",
        measured_on=b.measured_on or "", measured_by=b.measured_by or "",
    )


def board_dict(b: m.Board) -> Dict[str, Any]:
    d = board_spec(b).to_dict()
    d["id"] = b.id
    d["board_key"] = b.board_key
    return d


# -- profiles ------------------------------------------------------------------
def active_profile(s: Session) -> Optional[m.Profile]:
    return s.scalar(select(m.Profile).where(m.Profile.kind == "rig", m.Profile.status == "approved"))


def get_profile(s: Session, pid: int) -> m.Profile:
    p = s.get(m.Profile, pid)
    if p is None:
        raise DomainError("NOT_FOUND", f"profile {pid} not found", 404)
    return p


def _all_versions(s: Session, kind: str) -> List[str]:
    return [v for v in s.scalars(select(m.Profile.rig_version).where(m.Profile.kind == kind))]


def next_rig_version(s: Session, intrinsics_changed: bool) -> str:
    latest = pdoc.latest_version([v for v in _all_versions(s, "rig")])
    return pdoc.next_version(latest, intrinsics_changed)


def next_intrinsic_label(s: Session) -> str:
    n = len(_all_versions(s, "intrinsic")) + 1
    return f"I{n:04d}"


def intrinsics_of(c: m.CameraCalibration) -> Intrinsics:
    d = dict(c.dist)
    return Intrinsics.from_dict({"K": c.K, "dist": d, "image_size": c.resolution or [0, 0], "rms_px": c.rms_px, "std_intrinsics": c.std_intrinsics or {}})


def T_of(c: m.CameraCalibration) -> Optional[np.ndarray]:
    if c.R is None or c.t is None:
        return None
    T = np.eye(4)
    T[:3, :3] = np.asarray(c.R, dtype=float)
    T[:3, 3] = np.asarray(c.t, dtype=float)
    return T


def resolve_intrinsics(s: Session, camera_ids: Sequence[str], profile_id: Optional[int] = None) -> Dict[str, Tuple[Intrinsics, int]]:
    """Intrinsics per camera: from ``profile_id`` where it has the camera, else the
    newest approved (or draft, if none approved) intrinsic or rig calibration."""
    out: Dict[str, Tuple[Intrinsics, int]] = {}
    if profile_id is not None:
        for c in get_profile(s, profile_id).cameras:
            if c.camera_id in camera_ids:
                out[c.camera_id] = (intrinsics_of(c), c.intrinsics_source_profile or profile_id)
    for cam in camera_ids:
        if cam in out:
            continue
        q = (
            select(m.CameraCalibration, m.Profile)
            .join(m.Profile, m.CameraCalibration.profile_id == m.Profile.id)
            .where(m.CameraCalibration.camera_id == cam, m.Profile.status.in_(["approved", "superseded", "draft"]))
            .order_by((m.Profile.status == "approved").desc(), m.Profile.created_at.desc())
        )
        row = s.execute(q).first()
        if row:
            c, p = row
            out[cam] = (intrinsics_of(c), c.intrinsics_source_profile or p.id)
    return out


def profile_summary(s: Session, p: m.Profile) -> Dict[str, Any]:
    return {
        "id": p.id,
        "kind": p.kind,
        "rig_version": p.rig_version,
        "status": p.status,
        "parent_id": p.parent_id,
        "created_by": user_name(s, p.created_by),
        "created_at": p.created_at.isoformat() if p.created_at else None,
        "approved_by": user_name(s, p.approved_by),
        "approved_at": p.approved_at.isoformat() if p.approved_at else None,
        "rejected_reason": p.rejected_reason,
        "sessions": p.sessions or [],
        "git_commit": p.git_commit,
        "mean_reproj_px": p.mean_reproj_px,
        "p95_reproj_px": p.p95_reproj_px,
        "scale_error_mm": p.scale_error_mm,
        "intrinsics_changed": p.intrinsics_changed,
        "camera_ids": [c.camera_id for c in p.cameras],
    }


def profile_document(s: Session, p: m.Profile) -> Dict[str, Any]:
    """rig.json (spec 10.3) built from the database rows."""
    board = s.get(m.Board, p.board_id) if p.board_id else None
    cams_db = {c.id: c for c in s.scalars(select(m.Camera))}
    cams = []
    for c in p.cameras:
        cams.append(
            pdoc.camera_entry(
                c.camera_id,
                c.K,
                c.dist,
                c.R if c.R is not None else np.eye(3),
                c.t if c.t is not None else [0, 0, 0],
                resolution=c.resolution,
                serial=cams_db[c.camera_id].serial if c.camera_id in cams_db else "",
                lens={"model": cams_db[c.camera_id].lens_model if c.camera_id in cams_db else None,
                      "focal_mm": cams_db[c.camera_id].focal_mm if c.camera_id in cams_db else None,
                      "focus_normalised": (c.lens or {}).get("focus_normalised"),
                      "iris": (c.lens or {}).get("iris")},
                rms_px=c.rms_px,
                p95_px=c.p95_px,
                n_obs=c.n_obs,
                intrinsics_source_profile=_version_of(s, c.intrinsics_source_profile),
            )
        )
        if c.R is None:
            cams[-1]["R"] = None
            cams[-1]["t"] = None
            cams[-1]["center_m"] = None
    return pdoc.rig_document(
        p.rig_version,
        p.status,
        cams,
        {"id": board.board_key if board else None, "square_mm": board.square_mm if board else None,
         "marker_mm": board.marker_mm if board else None, "dictionary": board.dictionary if board else None},
        {"mean_reproj_px": p.mean_reproj_px, "p95_reproj_px": p.p95_reproj_px, "scale_error_mm": p.scale_error_mm},
        {"sessions": p.sessions or [], "git_commit": p.git_commit, "software": p.software, "parameters": p.parameters},
        approved_by=user_name(s, p.approved_by),
        approved_at=p.approved_at.isoformat() if p.approved_at else None,
    )


def _version_of(s: Session, pid: Optional[int]) -> Optional[str]:
    if pid is None:
        return None
    p = s.get(m.Profile, pid)
    return p.rig_version if p else None


def create_profile(
    s: Session,
    kind: str,
    cameras: List[Dict[str, Any]],
    sessions: List[str],
    board_id: Optional[int],
    created_by: Optional[int],
    git_commit: str,
    software: str,
    parameters: Mapping[str, Any],
    quality: Mapping[str, Any],
    extra: Optional[Mapping[str, Any]] = None,
) -> m.Profile:
    """FR-19: a new draft, never overwriting an older profile."""
    parent = active_profile(s) if kind == "rig" else None
    intrinsics_changed = True
    if kind == "rig" and parent is not None:
        prev = {c.camera_id: c for c in parent.cameras}
        intrinsics_changed = any(
            c["camera_id"] not in prev
            or not np.allclose(np.asarray(c["K"]), np.asarray(prev[c["camera_id"]].K), rtol=1e-9, atol=1e-9)
            or (c.get("resolution") and prev[c["camera_id"]].resolution and list(c["resolution"]) != list(prev[c["camera_id"]].resolution))
            for c in cameras
        )
    version = next_rig_version(s, intrinsics_changed) if kind == "rig" else next_intrinsic_label(s)
    p = m.Profile(
        kind=kind,
        rig_version=version,
        status="draft",
        parent_id=parent.id if parent else None,
        created_by=created_by,
        sessions=list(sessions),
        board_id=board_id,
        git_commit=git_commit,
        software=software,
        parameters=dict(parameters),
        mean_reproj_px=quality.get("mean_reproj_px"),
        p95_reproj_px=quality.get("p95_reproj_px"),
        scale_error_mm=quality.get("scale_error_mm"),
        intrinsics_changed=intrinsics_changed if kind == "rig" else True,
        extra=dict(extra or {}),
    )
    s.add(p)
    s.flush()
    for c in cameras:
        s.add(
            m.CameraCalibration(
                profile_id=p.id,
                camera_id=c["camera_id"],
                K=c["K"],
                dist=c["dist"],
                R=c.get("R"),
                t=c.get("t"),
                center_mm=c.get("center_mm"),
                rms_px=c.get("rms_px"),
                p95_px=c.get("p95_px"),
                n_obs=c.get("n_obs"),
                resolution=c.get("resolution"),
                lens=c.get("lens"),
                std_intrinsics=c.get("std_intrinsics"),
                intrinsics_source_profile=c.get("intrinsics_source_profile") or None,
            )
        )
    s.flush()
    s.refresh(p)
    audit(s, created_by, "profile_created", "profile", p.id, None, {"rig_version": version, "kind": kind})
    return p


def approve_profile(s: Session, pid: int, user_id: int, profiles_root: Any, max_rms_px: float = 1.0) -> m.Profile:
    """FR-20: make a draft the baseline; the old one becomes superseded (spec 9.5)."""
    p = get_profile(s, pid)
    if p.status != "draft":
        raise DomainError("NOT_DRAFT", f"profile v{p.rig_version} is {p.status}; only drafts can be approved", 409)
    # NFR-01: intrinsic RMS over 1.0 px blocks approval.
    bad = [c.camera_id for c in p.cameras if c.rms_px is not None and c.rms_px > max_rms_px]
    if bad:
        raise DomainError("RMS_TOO_HIGH", f"reprojection RMS above {max_rms_px} px on {', '.join(bad)} blocks approval", 409, {"cameras": bad})
    if p.kind == "rig":
        old = active_profile(s)
        if old is not None and old.id != p.id:
            old.status = "superseded"
            audit(s, user_id, "profile_superseded", "profile", old.id, {"status": "approved"}, {"status": "superseded"})
        s.flush()
    p.status = "approved"
    p.approved_by = user_id
    p.approved_at = now()
    s.flush()
    audit(s, user_id, "profile_approved", "profile", p.id, {"status": "draft"}, {"status": "approved", "rig_version": p.rig_version})
    if p.kind == "rig":
        doc = profile_document(s, p)
        pdoc.write_profile_files(profiles_root, doc)
        pdoc.set_baseline(profiles_root, p.rig_version)
    return p


def reject_profile(s: Session, pid: int, user_id: int, reason: str) -> m.Profile:
    p = get_profile(s, pid)
    if p.status != "draft":
        raise DomainError("NOT_DRAFT", f"profile v{p.rig_version} is {p.status}; only drafts can be rejected", 409)
    p.status = "rejected"
    p.rejected_reason = reason
    audit(s, user_id, "profile_rejected", "profile", p.id, {"status": "draft"}, {"status": "rejected", "reason": reason})
    return p


def baseline_cameras(p: m.Profile) -> Dict[str, BaselineCamera]:
    out = {}
    for c in p.cameras:
        T = T_of(c)
        if T is None:
            continue
        lens = c.lens or {}
        out[c.camera_id] = BaselineCamera(
            c.camera_id, T, intrinsics_of(c), rms_px=c.rms_px,
            lens={"focus_normalised": lens.get("focus_normalised"), "zoom_mm": lens.get("zoom_mm")},
        )
    return out


def baseline_lens(s: Session) -> Dict[str, Dict[str, Optional[float]]]:
    p = active_profile(s)
    if p is None:
        return {}
    return {c.camera_id: {"focus_normalised": (c.lens or {}).get("focus_normalised"), "zoom_mm": (c.lens or {}).get("zoom_mm")} for c in p.cameras}


# -- verifications and alerts --------------------------------------------------------
def reference_targets(s: Session, baseline_id: int) -> Optional[Dict[str, Any]]:
    """Target poses fixed by the first verification against this baseline."""
    v = s.scalar(
        select(m.Verification).where(m.Verification.baseline_profile_id == baseline_id, m.Verification.is_reference.is_(True))
    )
    return (v.summary or {}).get("targets") if v else None


def verification_dict(s: Session, v: m.Verification, with_results: bool = True) -> Dict[str, Any]:
    base = s.get(m.Profile, v.baseline_profile_id)
    d: Dict[str, Any] = {
        "id": v.id,
        "session_id": v.session_id,
        "baseline_profile_id": v.baseline_profile_id,
        "baseline_version": base.rig_version if base else None,
        "ts": v.ts.isoformat() if v.ts else None,
        "target_misplaced": v.target_misplaced,
        "is_reference": v.is_reference,
        "summary": v.summary,
        "created_by": user_name(s, v.created_by),
    }
    if with_results:
        d["results"] = [
            {
                "camera_id": r.camera_id,
                "d_trans_mm": r.d_trans_mm,
                "d_rot_deg": r.d_rot_deg,
                "d_reproj_px": r.d_reproj_px,
                "status": r.status,
                "action": r.action,
                "reasons": r.reasons or [],
                "detail": r.detail or {},
            }
            for r in v.results
        ]
    return d


def latest_movement(s: Session) -> Dict[str, Dict[str, Any]]:
    """Latest movement result per camera, for the overview cards."""
    sub = select(m.MovementResult.camera_id, func.max(m.MovementResult.id).label("mid")).group_by(m.MovementResult.camera_id).subquery()
    out = {}
    for r in s.scalars(select(m.MovementResult).join(sub, m.MovementResult.id == sub.c.mid)):
        v = s.get(m.Verification, r.verification_id)
        out[r.camera_id] = {
            "status": r.status,
            "action": r.action,
            "d_trans_mm": r.d_trans_mm,
            "d_rot_deg": r.d_rot_deg,
            "verification_id": r.verification_id,
            "ts": v.ts.isoformat() if v and v.ts else None,
        }
    return out


def create_alert(s: Session, severity: str, source: str, text: str, camera_id: Optional[str] = None, verification_id: Optional[int] = None) -> m.Alert:
    a = m.Alert(severity=severity, source=source, text=text, camera_id=camera_id, verification_id=verification_id)
    s.add(a)
    s.flush()
    return a


def alert_dict(s: Session, a: m.Alert) -> Dict[str, Any]:
    return {
        "id": a.id,
        "ts": a.ts.isoformat() if a.ts else None,
        "camera_id": a.camera_id,
        "severity": a.severity,
        "source": a.source,
        "text": a.text,
        "verification_id": a.verification_id,
        "acknowledged_by": user_name(s, a.acknowledged_by),
        "acknowledged_at": a.acknowledged_at.isoformat() if a.acknowledged_at else None,
    }


def acknowledge_alert(s: Session, alert_id: int, user_id: int) -> m.Alert:
    a = s.get(m.Alert, alert_id)
    if a is None:
        raise DomainError("NOT_FOUND", f"alert {alert_id} not found", 404)
    if a.acknowledged_at is None:
        a.acknowledged_by = user_id
        a.acknowledged_at = now()
        audit(s, user_id, "alert_acknowledged", "alert", alert_id)
    return a


# -- jobs ----------------------------------------------------------------------
def new_job_id() -> str:
    return "job_" + uuid.uuid4().hex[:20]


def job_dict(j: m.Job) -> Dict[str, Any]:
    return {
        "job_id": j.id,
        "type": j.type,
        "state": j.state,
        "progress": j.progress,
        "stage": j.stage,
        "message": j.message,
        "result": j.result,
        "error": j.error,
        "log_tail": (j.log or [])[-30:],
        "created_at": j.created_at.isoformat() if j.created_at else None,
        "started_at": j.started_at.isoformat() if j.started_at else None,
        "finished_at": j.finished_at.isoformat() if j.finished_at else None,
    }


def to_jsonable(obj: Any) -> Any:
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, (np.floating, np.integer)):
        return obj.item()
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    return obj


def camera_ids(cams: Iterable[CameraConfig]) -> List[str]:
    return [c.id for c in cams]
