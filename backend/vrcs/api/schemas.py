"""Request bodies (Pydantic). The OpenAPI schema at /docs is what the frontend types are generated from."""

from __future__ import annotations

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field


class LoginBody(BaseModel):
    name: str
    password: str


class CameraPatch(BaseModel):
    ip: Optional[str] = None
    lens_model: Optional[str] = None
    focal_mm: Optional[float] = None
    mount_label: Optional[str] = None
    serial: Optional[str] = None


class RecordBody(BaseModel):
    camera_ids: List[str]
    recording: bool
    clip_name: Optional[str] = None
    force: bool = Field(False, description="Start even when the sync check fails (logged)")


class LiveBody(BaseModel):
    camera_ids: List[str]


class CaptureStartBody(BaseModel):
    session_id: str
    camera_ids: Optional[List[str]] = Field(None, description="Default: the session's cameras that are live")


class SnapBody(BaseModel):
    require_still: bool = True


class AutoBody(BaseModel):
    on: bool


class ClipDownloadBody(BaseModel):
    session_id: str
    clips: List[str]


class BoardBody(BaseModel):
    board_id: str = Field(..., description="Board key, e.g. CHARUCO_A1_V1")
    squares_x: int
    squares_y: int
    square_mm: float = Field(..., description="Measured with calipers, not the design value")
    marker_mm: float
    dictionary: str = "DICT_5X5_1000"
    marker_id_offset: int = 0
    material: str = ""
    measured_on: Optional[str] = None
    measured_by: Optional[str] = None


class SessionBody(BaseModel):
    type: Literal["intrinsic", "extrinsic", "world_ref", "verification"]
    camera_ids: List[str]
    board_id: int
    notes: str = ""
    target_board_ids: List[int] = Field(default_factory=list, description="Verification targets (boards with distinct marker ids)")
    capture_metadata: bool = Field(True, description="Read format, lens, exposure and sync state from each camera now")


class ImportBody(BaseModel):
    source: str = Field(..., description="Folder on the workstation with CAM_xx sub-folders or CAM_xx in file names")
    link: bool = False


class TakeScanBody(BaseModel):
    source: str = Field(..., description="Folder on the workstation holding copied drives or renders, any layout")
    take_id: Optional[str] = Field(None, description="Look for this take only")


class TakeImportBody(BaseModel):
    source: str = Field(..., description="Folder on the workstation holding copied drives or renders, any layout")
    take_id: str
    link: bool = Field(False, description="Hard-link instead of copying (same disk only)")
    extract: bool = Field(True, description="Extract matched frames right after the import")
    every: int = 10
    frames: Optional[List[int]] = None
    sync: Literal["auto", "clock", "timecode", "flash", "none"] = "auto"


class TakeFetchBody(BaseModel):
    take_id: str
    kind: Literal["proxy", "braw"] = Field("proxy", description="proxy: H.264 1080p, decoded directly; braw: originals for Resolve")
    extract: bool = Field(True, description="Extract matched frames right after the download (proxy only)")
    every: int = 10
    frames: Optional[List[int]] = None
    sync: Literal["auto", "clock", "timecode", "flash", "none"] = "auto"


class ExtractBody(BaseModel):
    every: int = 10
    frames: Optional[List[int]] = Field(None, description="Shared session frame numbers")
    sync: Literal["auto", "clock", "timecode", "flash", "none"] = Field(
        "auto", description="Match clips by the cameras' measured clocks (software sync), by shared timecode, by a flash "
        "all cameras saw, or not at all (auto: clock, else timecode, else flash)")
    take_id: Optional[str] = Field(None, description="Take whose clock measurements to use (default: found by clip name/timecode)")
    start_timecodes: Optional[Dict[str, str]] = Field(None, description="Override: clip start timecode per camera, HH:MM:SS:FF")
    fps: Optional[float] = None


class DetectBody(BaseModel):
    camera_ids: Optional[List[str]] = None


class QCPatch(BaseModel):
    camera_id: str
    frames: List[int]
    decision: Literal["keep", "reject", "auto"]


class IntrinsicBody(BaseModel):
    session_id: str
    camera_ids: Optional[List[str]] = None
    model: Literal["opencv5", "rational8"] = "opencv5"


class ExtrinsicBody(BaseModel):
    session_id: str
    world_ref_session_id: Optional[str] = None
    intrinsics_profile_id: Optional[int] = None
    fixed_camera_ids: Optional[List[str]] = Field(None, description="Selective recalibration: Stable cameras held fixed")
    refine_intrinsics: bool = False
    world_ref_pose: Optional["BoardPose"] = Field(None, description="Measured world pose of the world_ref board; default: world.reference_board_pose")
    camera_ids: Optional[List[str]] = Field(None, description="Calibrate only these session cameras (e.g. a two-camera validation)")
    pose_graph: Optional[bool] = Field(None, description="Global pose-graph refinement before bundle adjustment; default: calibration.pose_graph")


class BoardPose(BaseModel):
    """Board face frame: origin at the board centre, x along a row, z out of the printed face."""

    position_m: List[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0], min_length=3, max_length=3)
    rotation_deg: List[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0], min_length=3, max_length=3)


class CheckerboardBody(BaseModel):
    """A plain black-and-white checkerboard, counted by inner corners (OpenCV patternSize)."""

    board_id: str = Field(..., min_length=1, max_length=64)
    inner_cols: int = Field(..., ge=2, le=60)
    inner_rows: int = Field(..., ge=2, le=60)
    square_mm: float = Field(..., gt=0, le=1000)
    material: Optional[str] = None
    measured_on: Optional[str] = None
    measured_by: Optional[str] = None


ExtrinsicBody.model_rebuild()


class RejectBody(BaseModel):
    reason: str


class VerifyBody(BaseModel):
    session_id: str


class TuneBody(BaseModel):
    verification_ids: List[int]


class SpatialUpdateBody(BaseModel):
    verification_id: int
    camera_ids: Optional[List[str]] = None  # default: the cameras the check found Moved
    include_watch: bool = False
    min_targets: Optional[int] = Field(None, ge=1, le=10, description="Override spatial.update.min_targets, e.g. 1 for a single fixed checkerboard")


class SpatialCheckBody(BaseModel):
    camera_ids: Optional[List[str]] = None
    auto_update: Optional[bool] = None  # default: settings spatial.watch.auto_draft


class SpatialWatchBody(BaseModel):
    enabled: bool
    interval_min: Optional[float] = Field(default=None, ge=1, le=24 * 60)
