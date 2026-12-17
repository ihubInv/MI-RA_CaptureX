"""SQLAlchemy models (spec 10.1).

The spec's ten tables, plus ``jobs`` (background job state that survives a
browser refresh or API restart, NFR-10) and ``alerts`` (alert history and
acknowledgement, FR-25). Full matrices live in JSON columns (JSONB on
PostgreSQL); bulk arrays stay on disk.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, List, Optional

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.types import TypeDecorator
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

JSONType = JSON().with_variant(JSONB(), "postgresql")


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


class UTCDateTime(TypeDecorator):  # type: ignore[type-arg]
    """Timestamps are stored in UTC and always come back timezone-aware.

    PostgreSQL keeps the offset itself; SQLite drops it, which would make the
    API emit naive ISO strings that browsers read as local time.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: Optional[dt.datetime], dialect: Any) -> Optional[dt.datetime]:
        if value is not None and value.tzinfo is not None:
            value = value.astimezone(dt.timezone.utc)
            if dialect.name == "sqlite":
                value = value.replace(tzinfo=None)
        return value

    def process_result_value(self, value: Optional[dt.datetime], dialect: Any) -> Optional[dt.datetime]:
        if value is not None and value.tzinfo is None:
            value = value.replace(tzinfo=dt.timezone.utc)
        return value


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    role: Mapped[str] = mapped_column(String(16))  # viewer | operator | approver | admin
    password_hash: Mapped[str] = mapped_column(String(256))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(64))
    entity: Mapped[str] = mapped_column(String(64))
    entity_id: Mapped[str] = mapped_column(String(64))
    before: Mapped[Optional[Any]] = mapped_column(JSONType)
    after: Mapped[Optional[Any]] = mapped_column(JSONType)


class Camera(Base):
    __tablename__ = "cameras"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)  # CAM_01..CAM_16, one row per physical slot
    serial: Mapped[str] = mapped_column(String(64), default="")
    model: Mapped[str] = mapped_column(String(64), default="Blackmagic PYXIS 6K")
    ip: Mapped[str] = mapped_column(String(64), default="")
    mount_label: Mapped[str] = mapped_column(String(128), default="")
    lens_model: Mapped[str] = mapped_column(String(128), default="")
    focal_mm: Mapped[Optional[float]] = mapped_column(Float)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class CameraStatus(Base):
    """Time series from the poller; keep 30 days at full detail."""

    __tablename__ = "camera_status"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    camera_id: Mapped[str] = mapped_column(ForeignKey("cameras.id"))
    ts: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow)
    state: Mapped[str] = mapped_column(String(16))
    firmware: Mapped[Optional[str]] = mapped_column(String(32))
    focus: Mapped[Optional[float]] = mapped_column(Float)
    zoom: Mapped[Optional[float]] = mapped_column(Float)
    iris: Mapped[Optional[float]] = mapped_column(Float)
    recording: Mapped[Optional[bool]] = mapped_column(Boolean)
    latency_ms: Mapped[Optional[float]] = mapped_column(Float)
    optics_changed: Mapped[bool] = mapped_column(Boolean, default=False)
    detail: Mapped[Optional[Any]] = mapped_column(JSONType)

    __table_args__ = (Index("ix_camera_status_cam_ts", "camera_id", "ts"),)


class Board(Base):
    """A board that is reprinted or re-measured gets a new row (new version)."""

    __tablename__ = "boards"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    board_key: Mapped[str] = mapped_column(String(64))  # e.g. CHARUCO_A1_V1
    version: Mapped[int] = mapped_column(Integer, default=1)
    squares_x: Mapped[int] = mapped_column(Integer)
    squares_y: Mapped[int] = mapped_column(Integer)
    square_mm: Mapped[float] = mapped_column(Float)
    marker_mm: Mapped[float] = mapped_column(Float)
    dictionary: Mapped[str] = mapped_column(String(32))
    marker_id_offset: Mapped[int] = mapped_column(Integer, default=0)
    material: Mapped[str] = mapped_column(String(128), default="")
    measured_on: Mapped[Optional[str]] = mapped_column(String(32))
    measured_by: Mapped[Optional[str]] = mapped_column(String(64))
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow)

    __table_args__ = (UniqueConstraint("board_key", "version"),)


class Session(Base):
    __tablename__ = "sessions"
    id: Mapped[str] = mapped_column(String(48), primary_key=True)  # 2026-12-16_EXT_0007
    type: Mapped[str] = mapped_column(String(16))  # intrinsic | extrinsic | world_ref | verification
    board_id: Mapped[int] = mapped_column(ForeignKey("boards.id"))
    operator_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"))
    started_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow)
    synced: Mapped[Optional[bool]] = mapped_column(Boolean)
    notes: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="created")  # created|imported|extracted|detected|calibrated|failed
    target_board_ids: Mapped[Optional[Any]] = mapped_column(JSONType)  # verification targets
    cameras: Mapped[List["SessionCamera"]] = relationship(back_populates="session", cascade="all, delete-orphan")


class SessionCamera(Base):
    __tablename__ = "session_cameras"
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), primary_key=True)
    camera_id: Mapped[str] = mapped_column(ForeignKey("cameras.id"), primary_key=True)
    frames_total: Mapped[int] = mapped_column(Integer, default=0)
    frames_kept: Mapped[int] = mapped_column(Integer, default=0)
    resolution: Mapped[Optional[Any]] = mapped_column(JSONType)
    fps: Mapped[Optional[float]] = mapped_column(Float)
    metadata_json: Mapped[Optional[Any]] = mapped_column("metadata", JSONType)  # lens, exposure, sync at capture
    session: Mapped[Session] = relationship(back_populates="cameras")


class Profile(Base):
    """status: draft | approved | superseded | rejected. Approved and superseded rows are read-only (trigger)."""

    __tablename__ = "profiles"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), default="rig")  # rig | intrinsic
    rig_version: Mapped[str] = mapped_column(String(16), unique=True)
    status: Mapped[str] = mapped_column(String(16), default="draft")
    parent_id: Mapped[Optional[int]] = mapped_column(ForeignKey("profiles.id"))
    created_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow)
    approved_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[Optional[dt.datetime]] = mapped_column(UTCDateTime())
    rejected_reason: Mapped[Optional[str]] = mapped_column(Text)
    sessions: Mapped[Optional[Any]] = mapped_column(JSONType)
    board_id: Mapped[Optional[int]] = mapped_column(ForeignKey("boards.id"))
    git_commit: Mapped[str] = mapped_column(String(64), default="unknown")
    software: Mapped[str] = mapped_column(String(32), default="")
    parameters: Mapped[Optional[Any]] = mapped_column(JSONType)
    mean_reproj_px: Mapped[Optional[float]] = mapped_column(Float)
    p95_reproj_px: Mapped[Optional[float]] = mapped_column(Float)
    scale_error_mm: Mapped[Optional[float]] = mapped_column(Float)
    intrinsics_changed: Mapped[bool] = mapped_column(Boolean, default=False)
    extra: Mapped[Optional[Any]] = mapped_column(JSONType)  # graph, board positions, consistency, job id
    cameras: Mapped[List["CameraCalibration"]] = relationship(
        back_populates="profile", order_by="CameraCalibration.camera_id", foreign_keys="CameraCalibration.profile_id"
    )


class CameraCalibration(Base):
    __tablename__ = "camera_calibrations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("profiles.id"))
    camera_id: Mapped[str] = mapped_column(ForeignKey("cameras.id"))
    K: Mapped[Any] = mapped_column(JSONType)
    dist: Mapped[Any] = mapped_column(JSONType)
    R: Mapped[Optional[Any]] = mapped_column(JSONType)
    t: Mapped[Optional[Any]] = mapped_column(JSONType)
    center_mm: Mapped[Optional[Any]] = mapped_column(JSONType)
    rms_px: Mapped[Optional[float]] = mapped_column(Float)
    p95_px: Mapped[Optional[float]] = mapped_column(Float)
    n_obs: Mapped[Optional[int]] = mapped_column(Integer)
    resolution: Mapped[Optional[Any]] = mapped_column(JSONType)
    lens: Mapped[Optional[Any]] = mapped_column(JSONType)  # focus/zoom/iris readouts at calibration time
    std_intrinsics: Mapped[Optional[Any]] = mapped_column(JSONType)
    intrinsics_source_profile: Mapped[Optional[int]] = mapped_column(ForeignKey("profiles.id"))
    profile: Mapped[Profile] = relationship(back_populates="cameras", foreign_keys=[profile_id])

    __table_args__ = (UniqueConstraint("profile_id", "camera_id"),)


class Verification(Base):
    __tablename__ = "verifications"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"))
    baseline_profile_id: Mapped[int] = mapped_column(ForeignKey("profiles.id"))
    ts: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow)
    target_misplaced: Mapped[Optional[bool]] = mapped_column(Boolean)
    is_reference: Mapped[bool] = mapped_column(Boolean, default=False)  # fixed the target poses for this baseline
    summary: Mapped[Optional[Any]] = mapped_column(JSONType)
    created_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"))
    results: Mapped[List["MovementResult"]] = relationship(back_populates="verification", order_by="MovementResult.camera_id")


class MovementResult(Base):
    __tablename__ = "movement_results"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    verification_id: Mapped[int] = mapped_column(ForeignKey("verifications.id"))
    camera_id: Mapped[str] = mapped_column(ForeignKey("cameras.id"))
    d_trans_mm: Mapped[Optional[float]] = mapped_column(Float)
    d_rot_deg: Mapped[Optional[float]] = mapped_column(Float)
    d_reproj_px: Mapped[Optional[float]] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16))
    action: Mapped[str] = mapped_column(String(40))
    reasons: Mapped[Optional[Any]] = mapped_column(JSONType)
    detail: Mapped[Optional[Any]] = mapped_column(JSONType)
    verification: Mapped[Verification] = relationship(back_populates="results")

    __table_args__ = (Index("ix_movement_cam", "camera_id", "verification_id"),)


class Alert(Base):
    __tablename__ = "alerts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    camera_id: Mapped[Optional[str]] = mapped_column(ForeignKey("cameras.id"))
    severity: Mapped[str] = mapped_column(String(8))  # high | medium | low
    source: Mapped[str] = mapped_column(String(16))  # verification | poller | system
    text: Mapped[str] = mapped_column(Text)
    verification_id: Mapped[Optional[int]] = mapped_column(ForeignKey("verifications.id"))
    acknowledged_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"))
    acknowledged_at: Mapped[Optional[dt.datetime]] = mapped_column(UTCDateTime())


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    type: Mapped[str] = mapped_column(String(40))
    state: Mapped[str] = mapped_column(String(16), default="queued")  # queued|running|succeeded|failed
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    stage: Mapped[Optional[str]] = mapped_column(String(64))
    message: Mapped[Optional[str]] = mapped_column(Text)
    params: Mapped[Optional[Any]] = mapped_column(JSONType)
    result: Mapped[Optional[Any]] = mapped_column(JSONType)
    error: Mapped[Optional[Any]] = mapped_column(JSONType)
    log: Mapped[Optional[Any]] = mapped_column(JSONType)
    created_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow)
    started_at: Mapped[Optional[dt.datetime]] = mapped_column(UTCDateTime())
    finished_at: Mapped[Optional[dt.datetime]] = mapped_column(UTCDateTime())
