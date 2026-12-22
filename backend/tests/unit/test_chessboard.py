"""Plain checkerboard: detection, sub-pixel accuracy and a corner order every camera agrees on."""

import numpy as np
import pytest

from vrcs.calibration import synthetic as S
from vrcs.calibration.camera_model import Intrinsics, project
from vrcs.calibration.charuco import BoardSpec, detect
from vrcs.calibration.transforms import make_T, rodrigues, transform_points

BOARD = BoardSpec.chessboard("CB_9X6_40", 9, 6, 40.0)
W, H = 1920, 1280
K = np.array([[1500.0, 0, W / 2], [0, 1500.0, H / 2], [0, 0, 1]])
INTR = Intrinsics(K=K, dist=np.zeros(5), image_size=(W, H))


def view(spin_deg, tilt=(0.25, -0.2), depth=0.9, board=BOARD):
    """T_cam_board: board facing the camera, turned ``spin_deg`` in its own plane, then tilted."""
    c = board.center_point()
    R = rodrigues([tilt[0], tilt[1], 0.0]) @ rodrigues([0, 0, np.radians(spin_deg)])
    return make_T(R, np.array([0.0, 0.0, depth]) - R @ c)


def test_spec():
    assert BOARD.inner_corners == (9, 6) and BOARD.squares_x == 10 and BOARD.is_chessboard
    assert not BOARD.orientation_ambiguous
    assert BoardSpec.chessboard("SYM", 8, 6, 30.0).orientation_ambiguous
    BOARD.validate()
    with pytest.raises(ValueError):
        BoardSpec.chessboard("BAD", 1, 6, 30.0).validate()


@pytest.mark.parametrize("spin", [0, 35, 90, 160, 180, 250, 270, 330])
def test_detect_in_board_order_at_any_rotation(spin):
    T = view(spin)
    img = S.render_image([(BOARD, T)], K, (W, H), seed=spin)
    d = detect(img, BOARD, min_corners=12)
    assert d is not None and len(d) == 54
    assert list(d.ids) == list(range(54))
    truth = project(transform_points(T, BOARD.corner_points()[d.ids]), K, INTR.dist)
    err = np.linalg.norm(truth - d.corners, axis=1)
    assert np.median(err) < 0.25 and err.max() < 1.0, (spin, np.median(err), err.max())


def test_downscaled_detection_refined_at_full_resolution():
    T = view(20, depth=1.4)
    img = S.render_image([(BOARD, T)], K, (W, H), seed=3)
    d = detect(img, BOARD, downscale=0.5)
    assert d is not None
    truth = project(transform_points(T, BOARD.corner_points()[d.ids]), K, INTR.dist)
    assert np.median(np.linalg.norm(truth - d.corners, axis=1)) < 0.25


def test_partial_board_is_not_detected():
    T = view(0, tilt=(0, 0), depth=0.5)
    T[:3, 3] += np.array([0.25, 0, 0])  # board half out of the image
    img = S.render_image([(BOARD, T)], K, (W, H))
    assert detect(img, BOARD) is None
