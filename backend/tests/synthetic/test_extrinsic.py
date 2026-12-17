"""Level 1: camera centres within 1 mm, rotations within 0.02 deg, graph split detected (spec 14)."""

import numpy as np
import pytest

from vrcs.calibration import synthetic as S
from vrcs.calibration.extrinsic import calibrate_extrinsics, check_selective_consistency
from vrcs.calibration.intrinsic import CalibrationError
from vrcs.calibration.transforms import pose_delta, transform_points
from vrcs.calibration.validation import scale_check_two_boards, triangulate


def test_full_rig_recovers_ground_truth(rig, calibrated):
    assert set(calibrated.cameras) == set(rig.cameras)
    assert calibrated.world_defined_by == "world_ref"
    for c in rig.cameras:
        mm, deg = pose_delta(rig.T_cam_world[c], calibrated.cameras[c].T_cam_world)
        assert mm < 1.0, (c, mm)
        assert deg < 0.02, (c, deg)
    assert calibrated.mean_px < 1.0  # NFR-02
    assert calibrated.ba.mean_px <= calibrated.ba.initial_mean_px


def test_world_frame_is_z_up(calibrated):
    # Ring B cameras sit at 2.2 m, ring A at 1.0 m in the synthetic lab.
    zs = {c: e.center_m[2] for c, e in calibrated.cameras.items()}
    assert zs["CAM_01"] == pytest.approx(1.0, abs=2e-3)
    assert zs["CAM_09"] == pytest.approx(2.2, abs=2e-3)


def test_graph_split_detected(rig, rig_detections):
    """Remove every view CAM_05 shares with the rest: calibration must stop and name it."""
    dets = {c: list(v) for c, v in rig_detections.items()}
    others = {d.frame for c, v in dets.items() if c != "CAM_05" for d in v}
    # A board held close in front of CAM_05 alone gives it private views only.
    T_front = np.linalg.inv(rig.T_cam_world["CAM_05"]) @ S.make_T(np.eye(3), [-0.33, -0.24, 0.9])
    priv = S.observe(rig, {10_001: T_front}, seed=9)
    assert priv["CAM_05"]
    # Only CAM_05's view of it is kept, as if the others' line of sight were blocked.
    dets["CAM_05"] = [d for d in dets["CAM_05"] if d.frame not in others] + priv["CAM_05"]
    with pytest.raises(CalibrationError) as e:
        calibrate_extrinsics(dets, rig.intrinsics, rig.board)
    assert e.value.code == "GRAPH_DISCONNECTED"
    assert "CAM_05" in e.value.details["cut_off"]


def test_selective_recalibration_holds_world_fixed(rig, calibrated):
    """Move CAM_03, recalibrate only it with stable cameras fixed (FR-24, spec 9.4)."""
    moved_rig = rig.copy_with_motion("CAM_03", [0.018, -0.004, 0.002], 2.1, axis=(0.2, 1, 0.1))
    dets = S.observe(moved_rig, S.random_board_path(60, seed=11), seed=12)
    fixed = {c: e.T_cam_world for c, e in calibrated.cameras.items() if c != "CAM_03"}
    intr = {c: e.intrinsics for c, e in calibrated.cameras.items()}
    res = calibrate_extrinsics(dets, intr, rig.board, fixed_T_cam_world=fixed)
    assert res.world_defined_by == "fixed_cameras"
    mm, deg = pose_delta(moved_rig.T_cam_world["CAM_03"], res.cameras["CAM_03"].T_cam_world)
    assert mm < 1.0 and deg < 0.02
    for c in fixed:
        assert np.allclose(res.cameras[c].T_cam_world, fixed[c])
    cons = check_selective_consistency(res, {c: e.rms_px for c, e in calibrated.cameras.items()})
    assert cons["consistent"]


def test_selective_needs_overlap_with_two_stable(rig, calibrated):
    dets = S.observe(rig, S.random_board_path(10, seed=21), seed=22)
    fixed = {"CAM_01": calibrated.cameras["CAM_01"].T_cam_world}
    with pytest.raises(CalibrationError) as e:
        calibrate_extrinsics(dets, rig.intrinsics, rig.board, fixed_T_cam_world=fixed)
    assert e.value.code == "INSUFFICIENT_OVERLAP"


def test_scale_check_two_boards(rig, calibrated):
    """FR-18: two boards a measured 1500 mm apart come back within 2 mm (NFR-03)."""
    A = S.random_board_path(1, seed=31)[0]
    B = A.copy()
    B[:3, 3] += np.array([1.5, 0.0, 0.0])
    da = S.observe(rig, {0: A}, seed=32)
    db = S.observe(rig, {0: B}, seed=33)
    da1 = {c: v[0] for c, v in da.items() if v}
    db1 = {c: v[0] for c, v in db.items() if v}
    intr = {c: e.intrinsics for c, e in calibrated.cameras.items()}
    T = {c: e.T_cam_world for c, e in calibrated.cameras.items()}
    sc = scale_check_two_boards(da1, db1, rig.board, rig.board, intr, T, 1500.0)
    assert abs(sc.error_mm) < 2.0


def test_triangulation(rig, calibrated):
    X = np.array([0.2, -0.3, 1.1])
    obs = []
    for c in ["CAM_01", "CAM_04", "CAM_10"]:
        e = calibrated.cameras[c]
        uv = S.project(transform_points(rig.T_cam_world[c], X[None]), rig.intrinsics[c].K, rig.intrinsics[c].dist)[0]
        obs.append((e.T_cam_world, e.intrinsics, uv))
    Xh, rms = triangulate(obs)
    assert np.linalg.norm(Xh - X) < 1e-3
