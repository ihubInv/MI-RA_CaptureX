"""Level 1 movement tests (spec 14) and Gate 3 (a 5 mm move flagged on that camera only)."""

import numpy as np
import pytest

from vrcs.calibration import synthetic as S
from vrcs.calibration.transforms import make_T, rodrigues
from vrcs.monitoring.movement import BaselineCamera, TargetObservation, alert_text, verify
from vrcs.monitoring.thresholds import (
    Action,
    RigAction,
    Status,
    Thresholds,
    classify_pose,
    tune_thresholds,
)

TARGETS = S.verification_targets()
TH = Thresholds()


@pytest.fixture(scope="module")
def baseline(calibrated):
    return {
        c: BaselineCamera(c, e.T_cam_world, e.intrinsics, rms_px=e.rms_px, lens={"focus_normalised": 0.42, "zoom_mm": 35.0})
        for c, e in calibrated.cameras.items()
    }


@pytest.fixture(scope="module")
def expected(rig, baseline):
    """The first check after approval fixes where each target belongs."""
    r = verify(baseline, take(rig, seed=41), TH)
    assert r.target_misplaced is None
    return {k: t.T_world_target for k, t in r.targets.items()}


def take(rig, moves=None, n=7, seed=40, expected=None):
    """A verification take: n still frames of every target, fresh noise in each frame.

    ``moves`` maps target_id -> a world transform applied to that target (misplacement).
    """
    out = []
    for i, (tid, board, T_wb) in enumerate(TARGETS):
        T = (moves or {}).get(tid, np.eye(4)) @ T_wb
        dets = S.observe(rig, {f: T for f in range(n)}, seed=seed * 10 + i, board=board)
        out.append(TargetObservation(tid, board, dets, None if expected is None else expected[tid]))
    return out


def seen_by(targets):
    return {c for t in targets for c, v in t.detections.items() if v}


def test_nothing_moved_all_stable(rig, baseline, expected):
    tk = take(rig, seed=42, expected=expected)
    r = verify(baseline, tk, TH)
    assert seen_by(tk) == set(rig.cameras), "every camera must see at least one target"
    for c in rig.cameras:
        assert r.cameras[c].status == Status.STABLE, (c, r.cameras[c].d_trans_mm, r.cameras[c].d_rot_deg)
    assert r.target_misplaced is False
    assert r.rig_action == RigAction.NONE


def test_cam03_moved_18mm_2deg_flagged_alone(rig, baseline, expected):
    moved = rig.copy_with_motion("CAM_03", [0.018, 0.0, 0.0], 2.1, axis=(0, 1, 0))
    r = verify(baseline, take(moved, seed=43, expected=expected), TH)
    m = r.cameras["CAM_03"]
    assert m.status == Status.MOVED and m.action == Action.EXTRINSIC
    assert m.d_trans_mm == pytest.approx(18.0, abs=1.0)
    assert m.d_rot_deg == pytest.approx(2.1, abs=0.05)
    assert all(r.cameras[c].status == Status.STABLE for c in rig.cameras if c != "CAM_03")
    assert r.target_misplaced is False
    assert r.rig_action == RigAction.SELECTIVE_EXTRINSIC
    alert = alert_text(m, "1.3")
    assert alert["severity"] == "high" and "Moved: 18.0 mm" in alert["text"]


def test_gate3_5mm_move(rig, baseline, expected):
    moved = rig.copy_with_motion("CAM_12", [0.0, 0.005, 0.0], 0.0)
    r = verify(baseline, take(moved, seed=44, expected=expected), TH)
    m = r.cameras["CAM_12"]
    assert m.status == Status.MOVED
    assert m.d_trans_mm == pytest.approx(5.0, abs=1.0)
    assert [c for c, x in r.cameras.items() if x.status == Status.MOVED] == ["CAM_12"]


def test_target_misplaced_flags_no_camera(rig, baseline, expected):
    """Shift one target: report "target misplaced" with zero cameras flagged."""
    shift = make_T(rodrigues([0, 0, np.radians(1.5)]), [0.03, -0.02, 0.0])
    r = verify(baseline, take(rig, {"VERIFY_1": shift}, seed=45, expected=expected), TH)
    assert r.targets["VERIFY_1"].misplaced is True
    assert all(not t.misplaced for k, t in r.targets.items() if k != "VERIFY_1")
    assert r.target_misplaced is True
    assert r.rig_action == RigAction.REPLACE_TARGET
    assert not [c for c, m in r.cameras.items() if m.status in (Status.MOVED, Status.WATCH)]


def test_target_misplaced_and_one_camera_moved(rig, baseline, expected):
    moved = rig.copy_with_motion("CAM_01", [0.0, 0.0, 0.010], 0.5)
    r = verify(baseline, take(moved, {"VERIFY_1": make_T(np.eye(3), [0.05, 0.0, 0.0])}, seed=46, expected=expected), TH)
    assert r.targets["VERIFY_1"].misplaced is True
    assert r.cameras["CAM_01"].status == Status.MOVED
    assert "CAM_01" in r.targets["VERIFY_1"].seen_by and "CAM_01" not in r.targets["VERIFY_1"].inliers
    assert [c for c, m in r.cameras.items() if m.status == Status.MOVED] == ["CAM_01"]


def test_offline_and_unseen(rig, baseline, expected):
    tk = take(rig, seed=47, expected=expected)
    for t in tk:
        t.detections["CAM_09"] = []
    r = verify(baseline, tk, TH, offline=["CAM_10"])
    assert r.cameras["CAM_10"].status == Status.NOT_VERIFIED and r.cameras["CAM_10"].action == Action.NETWORK_CHECK
    assert r.cameras["CAM_09"].status == Status.NOT_VERIFIED and "target not seen" in r.cameras["CAM_09"].reasons


def test_optics_changed_from_lens_readout(rig, baseline, expected):
    lens = {"CAM_11": {"focus_normalised": 0.47, "zoom_mm": 35.0}}
    r = verify(baseline, take(rig, seed=48, expected=expected), TH, lens_now=lens)
    assert r.cameras["CAM_11"].status == Status.OPTICS_CHANGED
    assert r.cameras["CAM_11"].action == Action.INTRINSIC_CHECK
    assert r.rig_action == RigAction.INTRINSIC_CHECK


def test_many_moved_means_full_recalibration(rig, baseline, expected):
    moved = rig
    for i, c in enumerate(["CAM_02", "CAM_06", "CAM_10", "CAM_14", "CAM_16"]):
        moved = moved.copy_with_motion(c, [0.01 * (-1) ** i, 0.006, 0.0], 0.4 + 0.1 * i, axis=(1, i, 0))
    r = verify(baseline, take(moved, seed=49, expected=expected), TH)
    assert sorted(c for c, m in r.cameras.items() if m.status == Status.MOVED) == ["CAM_02", "CAM_06", "CAM_10", "CAM_14", "CAM_16"]
    assert r.rig_action == RigAction.FULL_EXTRINSIC


def test_classify_worse_of_two():
    assert classify_pose(0.5, 0.01, TH) == Status.STABLE
    assert classify_pose(1.5, 0.01, TH) == Status.WATCH
    assert classify_pose(0.5, 0.3, TH) == Status.MOVED
    assert classify_pose(3.5, 0.0, TH) == Status.MOVED


def test_tune_thresholds():
    t = tune_thresholds({"CAM_01": [(0.1, 0.01), (0.9, 0.02), (0.2, 0.012)], "CAM_02": [(0.1, 0.01), (0.11, 0.01)]}, TH)
    assert t["CAM_01"].stable_mm == pytest.approx(max(1.0, 3 * np.std([0.1, 0.9, 0.2], ddof=1)))
    assert t["CAM_02"] == TH
