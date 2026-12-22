# SOP-03 Spatial synchronization with a plain checkerboard

Puts every camera of the rig into one 3D world frame using only a standard
black-and-white checkerboard (no ChArUco, no AprilTag), detects camera
movement against the approved baseline, and updates the moved cameras'
spatial relationships as a new draft version.

Temporal synchronization (clocks, timecode, take alignment) is not touched by
any of this. Frames from one board position must still be captured at the same
instant by every camera, which the existing temporal sync provides.

UI: **Spatial Synchronization** page, tab *Calibration workflow* (steps 1–9) and
tab *3D Camera Visualization & movement*.

## 1. The checkerboard

| Setting | Where | Example |
|---|---|---|
| Inner corners (cols × rows) | UI step 2, `POST /api/spatial/checkerboards`, or `config/boards/*.yaml` (`inner_cols`, `inner_rows`) | 9 × 6 |
| Square size (mm, **measured** after printing) | same | 60.0 |
| Camera resolution | read from the images of each session | 6048 × 4032 |
| Calibration image directory | the folder imported into each session (one `CAM_xx` sub-folder per camera) | `D:\shoots\cal\extrinsic` |
| Camera ids | camera inventory (`config/cameras.yaml`, Setup page) | CAM_01 … CAM_16 |

Inner corners are the corners where four squares meet: a board of 10 × 7
squares has 9 × 6 inner corners (OpenCV `patternSize`).

**Use one odd and one even count** (9 × 6, 7 × 10, 11 × 8 …). A board whose
counts are both odd or both even (8 × 6, 9 × 7) looks identical turned 180°,
so two cameras could number its corners in opposite orders. VRCS accepts such a
board for intrinsic calibration but refuses it for extrinsic calibration, the
world reference and verification (`AMBIGUOUS_BOARD`).

Corner numbering, the same in every camera: corner `id = row × cols + col`
sits at `((col+1)·s, (row+1)·s, 0)` in the board frame (origin at the outer
corner of the first black square, X along a row, Y down the columns, Z into the
board). Detection: `cv2.findChessboardCorners` (adaptive threshold, on a
down-scaled copy for speed), `cv2.cornerSubPix` at full resolution with a
window sized to the square spacing, then the grid is put in board order:
the X→Y turn must match the image's x→y turn (removes mirrored orders) and the
first square must be black (removes the 180° order). The whole inner-corner
grid must be visible; partial views are not detected.

## 2. Intrinsics (step 3)

Existing intrinsics are reused: extrinsic calibration takes, per camera, the
newest approved intrinsic or rig profile (else the newest draft). Calibrate only
cameras without intrinsics, or after a lens/focus change:

1. New *intrinsic* session, upload 15–30 images per camera: board close to the
   camera, covering the whole image including corners, tilted up to ~45°.
2. **Detect Checkerboard** → per-camera found / kept counts (blur and exposure QC).
3. **Start Intrinsic Calibration** (`cv2.calibrateCamera`, outlier views dropped
   and re-run). Reported per camera: K, fx, fy, cx, cy, radial k1 k2 k3,
   tangential p1 p2, RMS reprojection error, views used. Saved as an intrinsic
   profile; approve it (approver role).

## 3. World reference (step 2 and 4)

The world frame is: right-handed, metres, Z up, origin at the capture-volume
centre. It is fixed by a **reference checkerboard at a measured pose**, never
by a camera and never by assuming the board is at the origin.

Measure the board's placement and enter it (UI step 2, or
`world.reference_board_pose` in `config/settings.yaml`, or `world_ref_pose` in
`POST /api/calibrate/extrinsic`):

* `position_m`: board centre in world metres.
* `rotation_deg` = (rx, ry, rz): turns the board's face frame from "lying face
  up, rows along +X" about world X, then Y, then Z (R = Rz·Ry·Rx). The face
  frame: origin at the board centre, x along a row (corner 0 → corner 1), z out
  of the printed face.

Examples: flat on the floor at the centre, rows along +X → (0,0,0), (0,0,0).
Hung on the wall at Y = +1.5 m facing the volume, centre 1 m up, rows along +X
→ (0, 1.5, 1.0), (90, 0, 0).

Leave the board in place: it is also the movement-check target.

## 4. Extrinsics: two cameras first (step 4)

1. New *extrinsic* session; carry the board through the volume. Every frame is
   saved by every camera at the same instant. Show the board to neighbouring
   cameras together: not all 16 cameras need to see it at once, but every
   camera must be linked to the rest through frames it shares with others.
2. New *world_ref* session: a few frames of the fixed reference board.
3. Detect the checkerboard in both sessions.
4. **Start Extrinsic Calibration** on the first two selected cameras.
   Per view `solvePnP` → board pose in the camera (`Rodrigues` for R); the
   two cameras are linked through frames both saw
   (T_cam2_cam1 = T_cam2_board · T_board_cam1, averaged over shared frames),
   then bundle adjustment refines both camera poses and all board poses.
   The world frame: T_world_ref = T_world_board(measured) · T_board_ref.
5. Check the result against the room: camera positions (C = −Rᵀt, in mm) and
   the distance between the two cameras against a tape measure.

The two-camera test (`tests/synthetic/test_chessboard_two_camera.py`) runs this
chain on rendered images and compares with ground truth: relative transform
error ≈ 2 mm / 0.004°, world positions ≈ 10 mm / 0.2° with a single 0.54 m
reference board seen from 3.3 m. World accuracy is limited by how well the
reference board is seen: use a large board, close to the cameras, seen by
several cameras.

## 5. All cameras: global optimization (step 5)

**Start Global Optimization** runs on all cameras of the extrinsic session:

1. Board pose per camera and frame (`solvePnP` + `cornerSubPix` corners).
2. Camera graph: cameras linked by shared frames. Board frames from different
   positions are never mixed without their transforms; every relation goes
   through a board pose seen by both cameras.
   Disconnected cameras stop the run with `GRAPH_DISCONNECTED` naming them.
3. Chained poses along a maximum spanning tree, refined by a pose graph over
   every camera pair link.
4. Bundle adjustment of all camera poses and all board poses (Huber loss),
   minimising corner reprojection error.
5. World frame from the reference board's measured pose.

Stored per camera (draft rig profile): R, t (T_cam_world), position, rotation,
T_world_cam, reprojection RMS / p95; profile extra: camera graph,
world reference (board, pose, outline, cameras that saw it), board positions.

## 6. Camera pairs

All N(N−1)/2 pairs (120 for 16 cameras), `GET /api/spatial/pairs` (CSV with
`?format=csv`):

* `T_b_a` = T_cam_a→cam_b = T_world→cam_b · T_cam_a→world (maps camera a points
  into camera b), with `R_b_a`, `t_b_a_mm`; `T_a_b` is its inverse.
* distance between the centres, relative rotation, angle between optical axes.
* confidence: `direct` (the two cameras shared N board frames) or `indirect`
  (related through other cameras), and level high (≥ 10 shared frames, RMS ≤ 1 px)
  / medium (≥ 3) / low.

## 7. Validation and approval (steps 6 and 9)

A calibration is shown as validated only when every selected camera is solved,
the camera graph is one component, the world frame came from the reference
board and the geometry checks pass (rigid transforms, no coinciding cameras,
cameras around the volume). Reported: global mean / p95 and per-camera
reprojection error, missing or failed cameras, disconnected components.

Nothing is approved automatically. **Save Calibration Profile** approves a
draft (approver role): it becomes the baseline; the previous baseline is
superseded and stays read-only.

## 8. Movement detection (step 7)

Network connectivity cannot show that a camera moved. Each check re-measures
every camera from images of the fixed reference board:

* **Verify Camera Positions**: a *verification* session of uploaded images.
* **Detect Camera Movement (live)**: grabs frames from every camera's live
  stream (`spatial.live_check`).

The first check after approval records where the board is. Later checks solve
each camera's pose from the board and compare with the baseline: position
change (mm, and X/Y/Z), rotation change (degrees), status Stable / Watch /
Moved per `monitoring.thresholds` (per-camera overrides in
`monitoring.per_camera_thresholds`), alert for Moved cameras.

A camera is **Not verified, never Moved**, when it does not see the whole
board, or when its corners fit the solved pose worse than
`monitoring.max_observation_px` (blur, glare, mis-detection).

Identical checkerboards cannot be told apart, so a checkerboard rig uses one
fixed board (the reference board) as its verification target. Every camera that
should be checked must see it. One planar board gives a less well conditioned
pose than two boards; the check reports this per camera.

## 9. Updating the spatial relationships (step 8)

**Update Spatial Calibration** creates a new draft version from the check: the
moved cameras get their re-measured poses, every other camera row is copied
exactly from the baseline, the world frame stays the physical reference, and
the 15 pair transforms of each moved camera are recomputed. Geometry is
validated before the draft is written. The approved baseline is never
overwritten.

By default a camera is re-posed only from two or more targets
(`spatial.update.min_targets`). With the single fixed checkerboard, either tick
*accept a pose from the one fixed checkerboard* (`min_targets: 1` for that
update), or recalibrate the moved camera selectively: an extrinsic session
where the board is shown to the moved camera together with two stable cameras,
`fixed_camera_ids` = the stable cameras.

## 10. Commands

```
python -m vrcs.cli demo-data --out demo_cb --cameras 4 --board checkerboard   # rendered checkerboard dataset
pytest tests/unit/test_chessboard.py tests/synthetic/test_chessboard_two_camera.py \
       tests/synthetic/test_chessboard_16_cameras.py tests/integration/test_checkerboard_workflow.py
```

API: `POST /api/spatial/checkerboards`, `POST /api/sessions` (+ `/import`,
`/upload`, `/detect`), `POST /api/calibrate/intrinsic`,
`POST /api/calibrate/extrinsic` (`world_ref_pose`, `camera_ids`, `pose_graph`),
`GET /api/spatial/rig?profile_id=`, `GET /api/spatial/pairs`, `POST /api/verify`,
`POST /api/spatial/check`, `POST /api/spatial/plan` / `update` (`min_targets`),
`POST /api/profiles/{id}/approve`.
