"""16 cameras, one plain checkerboard: full rig, world frame, 120 pairs, movement.

The board is only detected when its whole inner-corner grid is in view
(as with cv2.findChessboardCorners), so no camera sees every frame and many
frames are seen by a few neighbouring cameras only: the calibration has to
join them through the camera graph and bundle adjustment.
"""

import numpy as np
import pytest

from vrcs.calibration import synthetic as S
from vrcs.calibration.charuco import BoardSpec, Detection
from vrcs.calibration.extrinsic import calibrate_extrinsics
from vrcs.calibration.intrinsic import CalibrationError
from vrcs.calibration.transforms import inv_T, pose_delta
from vrcs.calibration.world_frame import T_world_board_from_pose
from vrcs.monitoring.movement import BaselineCamera, TargetObservation, verify
from vrcs.monitoring.thresholds import Thresholds
from vrcs.spatial.geometry import all_pairs

BOARD = BoardSpec.chessboard("CB_9X6_100", 9, 6, 100.0)
# World reference: flat on the floor, 0.2 m off centre, turned 30 degrees.
T_WORLD_REF = T_world_board_from_pose(BOARD, (0.2, -0.1, 0.0), (0.0, 0.0, 30.0))
# Ring rig aimed at the volume centre; each camera pair faces the board between them.
AZ = [k * 45.0 + 22.5 for k in range(8)] + [k * 45.0 for k in range(8)]


@pytest.fixture(scope="module")
def rig():
    return S.make_ring_rig(seed=0, board=BOARD)


@pytest.fixture(scope="module")
def dets(rig):
    path = S.random_board_path(160, seed=21, face_azimuths_deg=AZ, azimuth_jitter_deg=12, max_tilt_deg=25, board=BOARD)
    ext = S.observe(rig, path, seed=22, board=BOARD)
    wr = S.observe(rig, {i: T_WORLD_REF for i in range(3)}, seed=23, board=BOARD)
    return ext, wr


@pytest.fixture(scope="module")
def calibrated(rig, dets):
    ext, wr = dets
    return calibrate_extrinsics(ext, rig.intrinsics, BOARD, world_ref_detections=wr, world_ref_T_world_board=T_WORLD_REF,
                                pose_graph=True)


def test_whole_board_or_nothing(rig, dets):
    ext, wr = dets
    for ds in ext.values():
        assert all(len(d) == 54 for d in ds)
    per_frame = {}
    for cam, ds in ext.items():
        for d in ds:
            per_frame.setdefault(d.frame, set()).add(cam)
    # No frame is seen by all 16 cameras; every camera still has views.
    assert max(len(v) for v in per_frame.values()) < 16
    assert all(len(ext[c]) >= 5 for c in rig.cameras)
    assert 0 < sum(bool(v) for v in wr.values()) < 16  # the floor board is not seen by every camera either


def test_16_cameras_in_world(rig, calibrated):
    res = calibrated
    assert res.world_defined_by == "world_ref" and len(res.graph.components) == 1 and len(res.cameras) == 16
    errs = {c: pose_delta(rig.T_cam_world[c], res.cameras[c].T_cam_world) for c in rig.cameras}
    worst_mm = max(e[0] for e in errs.values())
    worst_deg = max(e[1] for e in errs.values())
    assert worst_mm < 1.0 and worst_deg < 0.02, errs
    assert res.ba.mean_px < 0.5


def test_120_pairs_against_truth(rig, calibrated):
    est = {c: e.T_cam_world for c, e in calibrated.cameras.items()}
    edges = {(e[0], e[1]): w for e, w in calibrated.graph.edges.items()}
    pairs = all_pairs(est, edges, {c: e.rms_px for c, e in calibrated.cameras.items()})
    assert len(pairs) == 120
    for p in pairs:
        a, b = p["a"], p["b"]
        # T_cam_a_to_cam_b = T_world_to_cam_b @ T_cam_a_to_world
        T_true = rig.T_cam_world[b] @ inv_T(rig.T_cam_world[a])
        mm, deg = pose_delta(T_true, np.array(p["T_b_a"]))
        assert mm < 1.0 and deg < 0.02, (a, b, mm, deg)
        assert p["confidence"]["link"] == ("direct" if (a, b) in edges else "indirect")
    assert any(p["confidence"]["level"] == "high" for p in pairs)


def test_disconnected_cameras_are_reported(rig, dets):
    ext, _wr = dets
    # Keep only frames seen by cameras of the low ring: the high ring is cut off.
    low = set(rig.cameras[:8])
    cut = {c: (ds if c in low else ds[:0]) for c, ds in ext.items()}
    with pytest.raises(CalibrationError) as e:
        calibrate_extrinsics(cut, rig.intrinsics, BOARD)
    assert e.value.code == "GRAPH_DISCONNECTED" and set(e.value.details["cut_off"]) == set(rig.cameras[8:])


def test_movement_with_one_fixed_checkerboard(rig, calibrated):
    """The world_ref board left on its floor mark is the verification target."""
    base = {c: BaselineCamera(c, e.T_cam_world, e.intrinsics, rms_px=e.rms_px) for c, e in calibrated.cameras.items()}
    frames = {i: T_WORLD_REF for i in range(5)}

    def check(r, seed, expected=None, corrupt=None):
        d = S.observe(r, frames, seed=seed, board=BOARD)
        if corrupt:
            d[corrupt] = [Detection(x.frame, x.ids, x.corners + np.random.default_rng(1).normal(0, 4.0, x.corners.shape))
                          for x in d[corrupt]]
        return verify(base, [TargetObservation(BOARD.board_id, BOARD, d, expected)], Thresholds(), max_observation_px=2.0)

    first = check(rig, 31)
    seen = [c for c, m in first.cameras.items() if m.status.value != "not_verified"]
    assert len(seen) >= 6 and not any(m.status.value == "moved" for m in first.cameras.values())
    # Cameras that cannot see the board are Not verified, never Moved.
    for c, m in first.cameras.items():
        if c not in seen:
            assert m.reasons == ["target not seen"]
    expected = first.targets[BOARD.board_id].T_world_target

    cam = seen[0]
    moved = rig.copy_with_motion(cam, [0.012, 0.0, 0.0], 0.3, axis=(0, 1, 0))
    r = check(moved, 32, expected)
    assert [c for c, m in r.cameras.items() if m.status.value == "moved"] == [cam]
    assert r.cameras[cam].d_trans_mm == pytest.approx(12.0, abs=3.0)

    # A bad observation (corners 4 px off) is not trusted: Not verified, not Moved.
    r = check(moved, 33, expected, corrupt=cam)
    assert r.cameras[cam].status.value == "not_verified" and "unreliable" in r.cameras[cam].reasons[0]
