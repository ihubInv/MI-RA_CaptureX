// Response shapes of the VRCS API (backend/vrcs/api). Kept by hand; FastAPI serves the OpenAPI schema at /docs.

export type Role = "viewer" | "operator" | "approver" | "admin";
export type Health = "online" | "degraded" | "offline" | "unknown";
export type MoveStatus = "stable" | "watch" | "moved" | "optics_changed" | "not_verified";

export interface Camera {
  id: string;
  active: boolean;
  serial: string | null;
  model: string | null;
  ip: string;
  mount_label: string | null;
  lens_model: string | null;
  focal_mm: number | null;
}

export interface CameraStatus {
  camera_id: string;
  state: Health;
  ts: string | number | null;
  ping_ok: boolean | null;
  optics_changed: boolean;
  optics_reasons: string[];
  firmware: string | null;
  codec: string | null;
  resolution: string | null;
  frame_rate: number | string | null;
  focus: number | null;
  zoom: number | null;
  iris: number | null;
  recording: boolean | null;
  timecode: string | null;
  reference_locked: boolean | null;
  latency_ms: number | null;
}

export interface Movement {
  status: MoveStatus;
  action: string;
  d_trans_mm: number | null;
  d_rot_deg: number | null;
  verification_id: number;
  ts: string | null;
}

export interface CameraCard extends Camera {
  status: CameraStatus | null;
  movement: Movement | null;
}

export interface ProfileSummary {
  id: number;
  kind: "rig" | "intrinsic";
  rig_version: string;
  status: "draft" | "approved" | "superseded" | "rejected";
  parent_id: number | null;
  created_by: string | null;
  created_at: string | null;
  approved_by: string | null;
  approved_at: string | null;
  rejected_reason: string | null;
  sessions: string[];
  git_commit: string | null;
  mean_reproj_px: number | null;
  p95_reproj_px: number | null;
  scale_error_mm: number | null;
  intrinsics_changed: boolean | null;
  camera_ids: string[];
}

export interface ProfileCamera {
  camera_id: string;
  serial: string;
  resolution: [number, number] | null;
  lens: { model: string | null; focal_mm: number | null; focus_normalised: number | null; iris: number | null };
  K: number[][];
  dist: Record<string, number | string>;
  R: number[][] | null;
  t: number[] | null;
  center_m: number[] | null;
  rms_px: number | null;
  p95_px: number | null;
  n_obs: number | null;
  intrinsics_source_profile: string | null;
}

export interface Profile extends ProfileSummary {
  document: {
    rig_version: string;
    world_frame: Record<string, string>;
    board: Record<string, unknown>;
    quality: { mean_reproj_px: number | null; p95_reproj_px: number | null; scale_error_mm: number | null };
    cameras: ProfileCamera[];
    provenance: Record<string, unknown>;
  };
  extra: Record<string, any>;
}

export interface Overview {
  cameras: CameraCard[];
  totals: { cameras: number; states: Record<string, number>; open_alerts: number };
  active_profile: ProfileSummary | null;
  active_profile_age_days: number | null;
  last_verification: Verification | null;
  days_since_check: number | null;
  check_overdue: boolean;
  overdue_after_days: number;
}

export interface MovementRow {
  camera_id: string;
  d_trans_mm: number | null;
  d_rot_deg: number | null;
  d_reproj_px: number | null;
  status: MoveStatus;
  action: string;
  reasons: string[];
  detail: Record<string, any>;
}

export interface Verification {
  id: number;
  session_id: string;
  baseline_profile_id: number;
  baseline_version: string | null;
  ts: string | null;
  target_misplaced: boolean;
  is_reference: boolean;
  summary: {
    counts?: Record<string, number>;
    target_misplaced?: boolean;
    targets?: Record<string, any>;
    rig_action?: string;
    rig_message?: string;
  } | null;
  created_by: string | null;
  results?: MovementRow[];
}

export interface Alert {
  id: number;
  ts: string | null;
  camera_id: string | null;
  severity: "high" | "medium" | "low";
  source: string;
  text: string;
  verification_id: number | null;
  acknowledged_by: string | null;
  acknowledged_at: string | null;
}

export interface Job {
  job_id: string;
  type: string;
  state: "queued" | "running" | "succeeded" | "failed" | "cancelled";
  progress: number;
  stage: string | null;
  message: string | null;
  result: any;
  error: { code: string; message: string; details?: any } | null;
  log_tail: string[];
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface Board {
  id: number;
  board_key: string;
  board_id: string;
  squares_x: number;
  squares_y: number;
  square_mm: number;
  marker_mm: number;
  dictionary: string;
  marker_id_offset: number;
}

export type SessionType = "intrinsic" | "extrinsic" | "world_ref" | "verification";

export interface Session {
  id: string;
  type: SessionType;
  board: Board | null;
  target_board_ids: number[];
  operator: string | null;
  started_at: string | null;
  synced: boolean | null;
  notes: string | null;
  status: string | null;
  cameras: { camera_id: string; frames_total: number | null; frames_kept: number | null; resolution: any; fps: number | null }[];
  sync: Record<string, any>;
  alignment?: Alignment | Record<string, never>;
}

export interface QCRow {
  frame: number;
  kept: boolean;
  n_corners: number;
  blur: number | null;
  clipped: number | null;
  tilt_deg: number | null;
  override: "keep" | "reject" | null;
  reasons: string[];
}

export interface QCCamera {
  rows: QCRow[];
  image_size?: [number, number];
  coverage?: number[][] | null;
  [k: string]: any;
}

export interface Token {
  access_token: string;
  name: string;
  role: Role;
  expires_at: string;
}

export interface SyncIssue {
  code: string;
  message: string;
  blocking: boolean;
}

export interface CameraSync {
  camera_id: string;
  reachable: boolean;
  reference_locked: boolean | null;
  timecode: string | null;
  timecode_source: string | null;
  frame_rate: string | null;
  shutter: string | null;
  codec: string | null;
  offset_frames: number | null;
  rtt_ms: number | null;
  issues: SyncIssue[];
  ok: boolean;
}

export interface SyncReport {
  state: "frame_locked" | "timecode_matched" | "software_sync" | "unsynchronised";
  ok_to_record: boolean;
  fps: number | null;
  summary: string[];
  blocking: string[];
  cameras: CameraSync[];
}

export interface Alignment {
  method: "timecode" | "clock" | "flash" | "live" | "none";
  offsets: Record<string, number>;
  common_frames: number;
  fps: number | null;
  start_timecodes: Record<string, string | null>;
  flash: Record<string, { frame: number | null; rise: number; score: number; lead_fraction: number; ambiguous: boolean; reason: string }>;
  genlocked: boolean | null;
  synced: boolean;
  notes: string[];
  accuracy: string;
  clock?: Record<string, { k0: number; rate: number; residual_ms: number; start_lag_ms: number; drift_ppm: number; uncertainty_ms: number }>;
  take_id?: string | null;
  phase_spread_ms?: number | null;
}

export interface ClockSummary {
  measured: number;
  failed: string[];
  spread_s: number | null;
  max_uncertainty_ms: number | null;
}

export interface TakeScanFile {
  path: string;
  name: string;
  size: number | null;
  braw: boolean;
  matched_by: "name" | "timecode";
}

export interface TakeScanCamera {
  clip_name: string | null;
  start_timecode: string | null;
  files: TakeScanFile[];
  use: string | null;
  state: "ready" | "braw_only" | "missing";
}

export interface TakeScan {
  take_id: string;
  started_at: string | null;
  fps: number | null;
  camera_count: number;
  ready: number;
  braw_only: number;
  missing: number;
  cameras: Record<string, TakeScanCamera>;
}

export interface FolderScan {
  source: string;
  video_files: number;
  takes: TakeScan[];
  unmatched: string[];
  unmatched_count: number;
}

export interface TakeRemoteFile {
  name: string;
  size: number | null;
}

export interface TakeRemote {
  take_id: string;
  recording: boolean;
  cameras: Record<string, { braw: TakeRemoteFile | null; proxy: TakeRemoteFile | null; error?: string }>;
  bytes: { braw: number; proxy: number };
  count: { braw: number; proxy: number };
}

export interface TakeBrief {
  take_id: string;
  camera_ids: string[];
  fps: number;
  started_at: string;
  stopped_at: string | null;
  clock_summary?: ClockSummary;
  clock_summary_stop?: ClockSummary;
  clips: Record<string, { name: string; start_timecode: string | null; frames?: number }>;
  stream?: { mode: "streaming" | "idle"; started: string[]; still_idle: string[]; mixed: boolean } | null;
  stop_wait_ms?: number | null;
  alignment?: TakeAlignment | null;
}

/** Where each camera's clip starts and ends vs the rig median (backend acquisition/record_timing.py). */
export interface TakeAlignment {
  cameras: Record<string, { start_ms: number; end_ms: number; frames: number; start_ok: boolean; end_ok: boolean }>;
  tolerance_ms: number;
  start_spread_ms: number;
  end_spread_ms: number;
  common_frames: number;
  bad_start: string[];
  bad_end: string[];
  ok: boolean;
}

// Live view (Live page)
export interface LiveCamera {
  camera_id: string;
  ip: string;
  mount_label: string;
  reachable: boolean;
  status: "Idle" | "Connecting" | "Streaming" | "Flushing" | "Interrupted" | string | null;
  bitrate: number | null;
  platform: string | null;
  points_at_vrcs: boolean | null;
  error: string | null;
  path: string | null;
  expected_path: string;
  online: boolean;
  unexpected_path: boolean;
}

export interface LiveOverview {
  config: { server_ip: string; webrtc_port: number; hls_port: number; rtmp_port: number };
  mediamtx: { running: boolean; error: string | null; paths: number };
  cameras: LiveCamera[];
}

export interface LiveResult extends LiveCamera {
  ok: boolean;
  action: string;
  message: string;
  refused?: boolean;
}

// Calibration capture from the live streams
export interface CaptureCam {
  connected: boolean;
  error: string | null;
  fps: number | null;
  motion: number | null;
  still: boolean;
  offset_ms: number | null;
}

export interface CaptureStatus {
  active: boolean;
  session_id?: string;
  auto?: boolean;
  snaps?: number;
  all_still?: boolean;
  cameras?: Record<string, CaptureCam>;
  offsets_ms?: Record<string, number>;
  last?: { frame: number; boards: number; max_match_ms: number | null; offsets_used: boolean; corners: Record<string, number> } | null;
  missing?: string[];
}

export interface SnapResult {
  ok: boolean;
  reason?: string;
  moving?: string[];
  frame?: number;
  boards?: number;
  max_match_ms?: number | null;
  cameras?: Record<string, { corners: number; match_ms: number }>;
}

export interface FrameIndex {
  cameras: string[];
  frames: Record<string, number[]>;
  common: number[];
  all: number[];
  corners: Record<string, Record<string, number>>;
}

export interface CaptureLogEntry {
  frame: number;
  boards: number;
  max_match_ms: number | null;
  offsets_used: boolean;
  cameras: Record<string, { corners: number; match_ms: number }>;
}

// ---- rig setup (/api/setup) ----
export interface SetupStatus {
  configured: boolean;
  workstation_ip: string | null;
  subnet_mask: string | null;
  cameras: number;
  with_mac: number;
  local: boolean;
  can_setup: boolean;
}
export interface NetAdapter {
  alias: string;
  description: string;
  status: string;
  speed: string;
  mac: string;
  ip: string | null;
  prefix: number | null;
  mask: string | null;
  static: boolean;
  is_workstation: boolean;
}
export interface FoundCamera {
  ip: string;
  mac: string | null;
  product: string;
  software: string | null;
  camera_number: number | null;
  recording: boolean | null;
  blackmagic_mac?: boolean;
  known_id: string | null;
  match: "mac" | "ip" | null;
  ip_changed: boolean;
  suggested_id: string;
}
export interface ScanResult {
  network: string;
  scanned: number;
  answered: number;
  cameras: FoundCamera[];
  missing: { id: string; ip: string; mac: string | null }[];
}
// ---- spatial sync (/api/spatial) ----
export interface SpatialPose {
  camera_id: string;
  position_mm: [number, number, number];
  quaternion_wxyz: [number, number, number, number];
  heading_deg: number;
  pitch_deg: number;
  roll_deg: number;
  viewing_direction: number[];
  up_direction: number[];
  T_cam_world: number[][];
  T_world_cam: number[][];
}
export interface SpatialRigCamera extends SpatialPose {
  K: number[][];
  resolution: [number, number] | null;
  rms_px: number | null;
}
export interface RigCheck {
  level: "error" | "warning";
  code: string;
  message: string;
  cameras: string[];
}
export interface SpatialRig {
  profile: ProfileSummary;
  world_frame: Record<string, string | null>;
  volume_mm: [number, number, number];
  cameras: SpatialRigCamera[];
  validation: { ok: boolean; checks: RigCheck[] };
  pose_graph: { edges: number; before: Record<string, number | null>; after: Record<string, number | null>; inconsistent_edges: any[] } | null;
  spatial_update: Record<string, any> | null;
  latest_movement: Record<string, Movement>;
  world_reference: WorldReference | null;
  checkerboard: { board_id: string; inner_corners: [number, number]; square_mm: number } | null;
  graph: { components: string[][] | null; reference: string | null; edges: { a: string; b: string; shared_frames: number }[] | null } | null;
  missing_cameras: string[];
}
export interface WorldReference {
  board_id: string;
  session_id: string;
  position_m: [number, number, number];
  rotation_deg: [number, number, number];
  T_world_board: number[][];
  outline_world_m: [number, number, number][];
  seen_by: string[];
}
export interface BoardPose {
  position_m: [number, number, number];
  rotation_deg: [number, number, number];
}
export interface Checkerboard extends Board {
  version: number;
  inner_cols: number;
  inner_rows: number;
  orientation_ambiguous: boolean;
  size_mm: [number, number];
  warning?: string;
}
export interface CameraPair {
  a: string;
  b: string;
  /** Maps camera b points into camera a. */
  T_a_b: number[][];
  /** T_cam_a_to_cam_b = T_world_to_cam_b · T_cam_a_to_world: maps camera a points into camera b. */
  T_b_a: number[][];
  R_b_a: number[][];
  t_b_a_mm: number[];
  baseline_mm: number;
  rotation_deg: number;
  axis_angle_deg: number;
  confidence: { link: "direct" | "indirect"; shared_frames: number; rms_px: number | null; level: "high" | "medium" | "low" };
}
export interface PairDelta {
  a: string;
  b: string;
  d_trans_mm: number;
  d_rot_deg: number;
  d_baseline_mm: number;
}
export interface SpatialCompare {
  verification: Verification;
  baseline_profile_id: number;
  baseline_version: string;
  baseline_is_active: boolean;
  has_poses: boolean;
  flagged: string[];
  cameras: {
    camera_id: string;
    status: MoveStatus;
    baseline: SpatialPose;
    current: SpatialPose | null;
    reproj_px: number | null;
    n_targets: number;
    d_trans_mm: number | null;
    d_rot_deg: number | null;
    d_position_mm: number[] | null;
  }[];
  pairs: PairDelta[];
}
export interface SpatialPlan {
  ok: boolean;
  updated: Record<string, { d_trans_mm: number; d_rot_deg: number; reproj_px: number; n_targets: number; status: string }>;
  skipped: Record<string, string>;
  unchanged: string[];
  anchors: string[];
  blocked: string[];
  validation: { ok: boolean; checks: RigCheck[] };
  comparison: { pairs: PairDelta[] };
}
export interface SpatialWatch {
  enabled: boolean;
  interval_min: number;
  last_job_id: string | null;
  last_started: string | null;
  next: string | null;
  last_error: string | null;
}

export interface SetupSaveResult {
  saved: number;
  added: string[];
  changed: string[];
  removed: string[];
  backup: string;
  workstation_ip: string;
}
