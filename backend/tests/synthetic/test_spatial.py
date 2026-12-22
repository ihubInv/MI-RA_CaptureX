"""Spatial sync: world-frame poses, all camera pairs, pose graph, automatic coordinate update."""

import itertools

import cv2
import numpy as np
import pytest

from vrcs.calibration import synthetic as S
from vrcs.calibration.camera_model import Intrinsics, project
from vrcs.calibration.charuco import BoardSpec, CameraDetections, Detection, detect
from vrcs.calibration.extrinsic import calibrate_extrinsics
from vrcs.calibration.graph import board_poses, build_graph, chain_poses
from vrcs.calibration.transforms import camera_center, inv_T, make_T, pose_delta, rodrigues, transform_points
from vrcs.monitoring.movement import BaselineCamera, TargetObservation, verify
from vrcs.monitoring.thresholds import Thresholds
from vrcs.spatial.geometry import all_pairs, camera_pose, compare_rigs, relative_transform, validate_rig
from vrcs.spatial.live_check import rescale_detections
from vrcs.spatial.pose_graph import refine_chain
from vrcs.spatial.update import MeasuredCamera, plan_update

TARGETS = S.verification_targets()


def quat_to_R(q):
    w, x, y, z = q
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ])


@pytest.fixture(scope="module")
def poses(calibrated):
    return {c: e.T_cam_world for c, e in calibrated.cameras.items()}


def test_120_pairs_are_consistent(poses):
    pairs = all_pairs(poses)
    assert len(pairs) == 16 * 15 // 2 == 120
    by = {(p["a"], p["b"]): np.asarray(p["T_a_b"]) for p in pairs}
    # Any loop of relative transforms closes: T_a_b @ T_b_c == T_a_c.
    for a, b, c in itertools.combinations(sorted(poses), 3):
        assert np.allclose(by[(a, b)] @ by[(b, c)], by[(a, c)], atol=1e-9)
    p = pairs[0]
    Xb = np.array([[0.1, -0.2, 1.5]])
    Xw = transform_points(inv_T(poses[p["b"]]), Xb)
    assert np.allclose(transform_points(np.asarray(p["T_a_b"]), Xb), transform_points(poses[p["a"]], Xw))
    assert p["baseline_mm"] == pytest.approx(np.linalg.norm(camera_center(poses[p["a"]]) - camera_center(poses[p["b"]])) * 1000)


def test_camera_pose_summary(rig, poses):
    for c, T in poses.items():
        d = camera_pose(c, T)
        assert np.allclose(d["position_mm"], camera_center(rig.T_cam_world[c]) * 1000, atol=1.0)
        assert np.allclose(quat_to_R(d["quaternion_wxyz"]), inv_T(T)[:3, :3], atol=1e-9)
        v = np.asarray(d["viewing_direction"])
        assert np.isclose(np.linalg.norm(v), 1.0)
        assert d["pitch_deg"] == pytest.approx(np.degrees(np.arcsin(v[2])))
    # A level camera at the origin looking along +X: heading 0, pitch 0, roll 0.
    R_world_cam = np.column_stack([[0, -1, 0], [0, 0, -1], [1, 0, 0]])  # columns: cam x, y, z in world
    d = camera_pose("X", make_T(R_world_cam.T, [0, 0, 0]))
    assert (d["heading_deg"], d["pitch_deg"], d["roll_deg"]) == pytest.approx((0.0, 0.0, 0.0), abs=1e-9)
    assert d["up_direction"] == pytest.approx([0, 0, 1])


def test_validate_rig(poses):
    v = validate_rig(poses)
    assert v["ok"], v
    bad = dict(poses)
    bad["CAM_02"] = poses["CAM_01"].copy()
    v = validate_rig(bad)
    assert not v["ok"] and any(x["code"] == "CAMERAS_COINCIDE" for x in v["checks"])
    bad["CAM_02"] = poses["CAM_02"].copy()
    bad["CAM_02"][:3, :3] *= 1.01
    assert any(x["code"] == "NOT_A_RIGID_TRANSFORM" for x in validate_rig(bad)["checks"])


def test_pose_graph_spreads_chain_error(rig, rig_detections):
    bp = board_poses(rig_detections, rig.intrinsics, rig.board)
    g = build_graph(bp, sorted(rig.cameras))
    T0 = chain_poses(bp, g)
    pg = refine_chain(bp, g, T0)
    assert pg is not None and pg.converged
    s = pg.summary()
    assert s["after"]["max_mm"] <= s["before"]["max_mm"]
    ref = g.reference
    truth = {c: rig.T_cam_world[c] @ inv_T(rig.T_cam_world[ref]) for c in rig.cameras}

    def worst(T):
        return max(pose_delta(truth[c], T[c])[0] for c in rig.cameras)

    assert worst(pg.T_cam_ref) <= worst(T0) + 0.5
    assert worst(pg.T_cam_ref) < 10.0


def test_extrinsics_with_pose_graph(rig, rig_detections, world_ref_detections):
    res = calibrate_extrinsics(rig_detections, rig.intrinsics, rig.board, world_ref_detections=world_ref_detections, pose_graph=True)
    assert res.pose_graph is not None and res.pose_graph["edges"] > 15
    for c in rig.cameras:
        mm, deg = pose_delta(rig.T_cam_world[c], res.cameras[c].T_cam_world)
        assert mm < 1.0 and deg < 0.02, (c, mm, deg)


def _take(rig, seed, expected=None):
    out = []
    for i, (tid, board, T_wb) in enumerate(TARGETS):
        dets = S.observe(rig, {f: T_wb for f in range(7)}, seed=seed * 10 + i, board=board)
        out.append(TargetObservation(tid, board, dets, None if expected is None else expected[tid]))
    return out


def _measured(r):
    return [MeasuredCamera(c, mv.status.value, mv.T_cam_world_current, mv.reproj_px, mv.n_targets, mv.n_frames, mv.consensus_inlier)
            for c, mv in r.cameras.items()]


def test_auto_update_reposes_only_the_moved_camera(rig, calibrated, poses):
    baseline = {c: BaselineCamera(c, e.T_cam_world, e.intrinsics, rms_px=e.rms_px) for c, e in calibrated.cameras.items()}
    first = verify(baseline, _take(rig, 51), Thresholds())
    expected = {k: t.T_world_target for k, t in first.targets.items()}
    moved = rig.copy_with_motion("CAM_03", [0.018, -0.004, 0.002], 2.1, axis=(0.2, 1, 0.1))
    r = verify(baseline, _take(moved, 52, expected), Thresholds())
    assert r.cameras["CAM_03"].status.value == "moved"
    plan = plan_update(poses, _measured(r), bool(r.target_misplaced), min_targets=1)
    assert plan.ok, plan.to_dict()
    assert set(plan.updated) == {"CAM_03"}
    assert len(plan.anchors) >= 10 and "CAM_03" not in plan.anchors
    new = dict(poses)
    new.update(plan.new_poses)
    # The new pose matches the camera's true pose in the same (preserved) world frame.
    mm, deg = pose_delta(moved.T_cam_world["CAM_03"], new["CAM_03"])
    assert mm < 1.5 and deg < 0.05, (mm, deg)
    # Every other camera keeps its baseline pose exactly.
    assert all(np.array_equal(new[c], poses[c]) for c in poses if c != "CAM_03")
    # Only the 15 pairs with CAM_03 change, and they match the true relative poses.
    cmp = compare_rigs(poses, new)
    assert cmp["changed"] == ["CAM_03"] and len(cmp["pairs"]) == 15
    for c in poses:
        if c == "CAM_03":
            continue
        T_true = relative_transform(moved.T_cam_world["CAM_03"], moved.T_cam_world[c])
        mm, deg = pose_delta(inv_T(T_true), inv_T(relative_transform(new["CAM_03"], new[c])))
        assert mm < 2.0 and deg < 0.06, (c, mm, deg)


def test_update_refuses_or_skips_when_unsafe(poses):
    T = poses["CAM_03"] @ make_T(rodrigues([0, 0.03, 0]), [0.01, 0, 0])
    rows = [MeasuredCamera(c, "stable", poses[c], 0.3, 2, 7, True) for c in poses if c not in ("CAM_03", "CAM_04", "CAM_05")]
    rows += [MeasuredCamera("CAM_03", "moved", T, 0.3, 2, 7, False),
             MeasuredCamera("CAM_04", "optics_changed", poses["CAM_04"], 2.0, 2, 7, True),
             MeasuredCamera("CAM_05", "moved", T, 0.3, 1, 7, False)]
    plan = plan_update(poses, rows, False)
    assert set(plan.updated) == {"CAM_03"} and "CAM_05" in plan.skipped
    plan = plan_update(poses, rows, False, camera_ids=["CAM_04"])
    assert not plan.ok and "optics" in plan.skipped["CAM_04"]
    plan = plan_update(poses, rows, target_misplaced=True)
    assert not plan.ok and plan.blocked
    # Moving CAM_03 onto CAM_02's position fails the geometry check.
    rows[-3] = MeasuredCamera("CAM_03", "moved", poses["CAM_02"], 0.3, 2, 7, False)
    plan = plan_update(poses, rows, False)
    assert not plan.ok and any("CAMERAS_COINCIDE" in b for b in plan.blocked)


def test_rescale_live_detections(tmp_path):
    p = tmp_path / "CAM_01.npz"
    CameraDetections("CAM_01", (1920, 1080), [Detection(1, [0, 1], [[0.0, 0.0], [959.5, 539.5]])]).save(p)
    assert rescale_detections(p, (6144, 3456)) is None
    d = CameraDetections.load(p)
    assert d.image_size == (6144, 3456)
    assert np.allclose(d.detections[0].corners, [[1.1, 1.1], [3071.5, 1727.5]])
    CameraDetections("CAM_02", (1920, 1080), [Detection(1, [0], [[1.0, 1.0]])]).save(tmp_path / "CAM_02.npz")
    assert "aspect" in rescale_detections(tmp_path / "CAM_02.npz", (6048, 4032))
    assert not (tmp_path / "CAM_02.npz").exists()


def test_apriltag_charuco_board_detected():
    """AprilTag markers work through the same ChArUco pipeline (dictionary DICT_APRILTAG_36h11)."""
    board = BoardSpec("APRIL", 8, 6, 40.0, 30.0, "DICT_APRILTAG_36h11")
    ppsq = 120
    img = board.render(px_per_square=ppsq)
    w, h = 1920, 1280
    K = np.array([[1500.0, 0, w / 2], [0, 1500.0, h / 2], [0, 0, 1]])
    intr = Intrinsics(K=K, dist=np.zeros(5), image_size=(w, h))
    T = make_T(rodrigues([0.2, -0.15, 0.05]), [-0.16, -0.12, 0.75])
    s = board.square_m / ppsq
    edges = np.array([[0, 0], [img.shape[1], 0], [img.shape[1], img.shape[0]], [0, img.shape[0]]], dtype=np.float64)
    dst = project(transform_points(T, np.c_[edges * s, np.zeros(4)]), K, intr.dist)
    H = cv2.getPerspectiveTransform((edges - 0.5).astype(np.float32), dst.astype(np.float32))
    cam = cv2.GaussianBlur(cv2.warpPerspective(img, H, (w, h), borderValue=255), (3, 3), 0.7)
    d = detect(cam, board, min_corners=12)
    assert d is not None and len(d) >= 30
    truth = project(transform_points(T, board.corner_points()[d.ids]), K, intr.dist)
    assert np.median(np.linalg.norm(truth - d.corners, axis=1)) < 0.3
