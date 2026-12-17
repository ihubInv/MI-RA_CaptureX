"""Level 1: recovered focal length within 0.2% (spec 14)."""

import numpy as np
import pytest

from vrcs.calibration import synthetic as S
from vrcs.calibration.intrinsic import CalibrationError, calibrate_intrinsics, coverage_heatmap


def test_intrinsics_recovered(rig):
    truth = rig.intrinsics["CAM_01"]
    views = S.intrinsic_views(truth, n=60, seed=3)
    r = calibrate_intrinsics(views, rig.board, truth.image_size)
    assert abs(r.intrinsics.fx / truth.fx - 1) < 0.002
    assert abs(r.intrinsics.fy / truth.fy - 1) < 0.002
    assert abs(r.intrinsics.K[0, 2] - truth.K[0, 2]) < 5
    assert r.rms < 0.5  # NFR-01 at 0.3 px noise
    assert r.intrinsics.std_intrinsics["fx"] > 0


def test_outlier_views_dropped(rig):
    truth = rig.intrinsics["CAM_02"]
    views = S.intrinsic_views(truth, n=40, seed=4)
    bad = views[5]
    bad.corners = bad.corners + np.random.default_rng(0).normal(0, 8, bad.corners.shape)
    r = calibrate_intrinsics(views, rig.board, truth.image_size)
    assert bad.frame in r.dropped_frames
    assert r.rms < r.first_pass_rms
    assert abs(r.intrinsics.fx / truth.fx - 1) < 0.002


def test_too_few_views(rig):
    views = S.intrinsic_views(rig.intrinsics["CAM_01"], n=3)
    with pytest.raises(CalibrationError) as e:
        calibrate_intrinsics(views, rig.board, (6048, 4032))
    assert e.value.code == "TOO_FEW_VIEWS"


def test_coverage_heatmap(rig):
    views = S.intrinsic_views(rig.intrinsics["CAM_01"], n=20)
    H = coverage_heatmap(views, (6048, 4032), (8, 6))
    assert H.shape == (6, 8) and H.sum() == sum(len(v) for v in views)
