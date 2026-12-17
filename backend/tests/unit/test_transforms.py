import numpy as np
import pytest

from vrcs.calibration.transforms import (
    average_rotations,
    camera_center,
    inv_T,
    make_T,
    pose_delta,
    rodrigues,
    rodrigues_batch,
    rotation_angle_deg,
    rotvec,
)


@pytest.mark.parametrize("angle", [0.0, 1e-7, 1e-4, 0.3, 1.5, 3.0, np.pi - 1e-6])
def test_rotvec_roundtrip(angle):
    axis = np.array([0.3, -0.5, 0.8])
    axis /= np.linalg.norm(axis)
    v = axis * angle
    R = rodrigues(v)
    assert np.allclose(R @ R.T, np.eye(3), atol=1e-12)
    assert np.allclose(rotvec(R), v, atol=1e-6)


def test_batch_matches_single():
    rng = np.random.default_rng(0)
    vs = rng.normal(0, 1, (20, 3))
    Rb = rodrigues_batch(vs)
    for v, R in zip(vs, Rb):
        assert np.allclose(R, rodrigues(v))


def test_small_angle_is_resolved():
    # 0.001 deg must be measurable: verification thresholds start at 0.05 deg.
    R = rodrigues(np.array([0, 0, np.radians(0.001)]))
    assert rotation_angle_deg(np.eye(3), R) == pytest.approx(0.001, rel=1e-6)


def test_inverse_and_center():
    R = rodrigues(np.array([0.1, 0.2, 0.3]))
    T = make_T(R, [1, 2, 3])
    assert np.allclose(T @ inv_T(T), np.eye(4))
    C = camera_center(T)
    assert np.allclose(R @ C + [1, 2, 3], 0)


def test_pose_delta_units():
    T = make_T(np.eye(3), [0, 0, 0])
    T2 = make_T(rodrigues([0, 0, np.radians(2.1)]), [0, 0, 0])
    mm, deg = pose_delta(T, T2)
    assert mm == pytest.approx(0, abs=1e-9)
    assert deg == pytest.approx(2.1)


def test_average_rotations_robust_to_outlier():
    rng = np.random.default_rng(1)
    R0 = rodrigues([0.2, -0.1, 0.4])
    Rs = [R0 @ rodrigues(rng.normal(0, 1e-3, 3)) for _ in range(9)] + [rodrigues([1.0, 1.0, 0.0])]
    Rm = average_rotations(Rs)
    assert rotation_angle_deg(R0, Rm) < 0.1
