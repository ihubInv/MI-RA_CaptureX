import cv2
import numpy as np

from vrcs.calibration.camera_model import Intrinsics, project
from vrcs.calibration.charuco import BoardSpec, CameraDetections, Detection, detect
from vrcs.calibration.synthetic import DEFAULT_BOARD
from vrcs.calibration.transforms import make_T, rodrigues, transform_points


def test_corner_points_match_opencv():
    ref = np.asarray(DEFAULT_BOARD.make_cv_board().getChessboardCorners(), dtype=float)
    assert np.allclose(ref, DEFAULT_BOARD.corner_points(), atol=1e-6)


def test_projection_matches_opencv():
    rng = np.random.default_rng(0)
    K = np.array([[4000.0, 0, 3000], [0, 4010, 2000], [0, 0, 1]])
    for dist in ([-0.1, 0.05, 1e-3, -5e-4, -0.01], [-0.1, 0.05, 1e-3, -5e-4, -0.01, 0.02, 0.001, 0.003]):
        d = np.array(dist)
        X = rng.uniform([-1, -1, 2], [1, 1, 5], (50, 3))
        ours = project(X, K, d)
        cv, _ = cv2.projectPoints(X, np.zeros(3), np.zeros(3), K, d)
        assert np.abs(ours - cv.reshape(-1, 2)).max() < 1e-6


def test_detect_on_rendered_image():
    """Render the board into a camera view and check detection accuracy end to end."""
    board = BoardSpec("T", 8, 6, 40.0, 30.0, "DICT_5X5_1000")
    ppsq = 120
    img = board.render(px_per_square=ppsq, margin_px=0)
    w, h = 1920, 1280
    K = np.array([[1500.0, 0, w / 2], [0, 1500.0, h / 2], [0, 0, 1]])
    intr = Intrinsics(K=K, dist=np.zeros(5), image_size=(w, h))
    T_cam_board = make_T(rodrigues([0.25, -0.2, 0.05]), [-0.16, -0.12, 0.75])
    # Homography from board pixels to camera pixels (board plane z=0).
    s = board.square_m / ppsq
    edges = np.array([[0, 0], [img.shape[1], 0], [img.shape[1], img.shape[0]], [0, img.shape[0]]], dtype=np.float64)
    X = np.c_[edges * s, np.zeros(4)]
    # OpenCV pixel coordinates refer to pixel centres: the board's outer edge is at -0.5.
    src = edges - 0.5
    dst = project(transform_points(T_cam_board, X), K, intr.dist)
    H = cv2.getPerspectiveTransform(src.astype(np.float32), dst.astype(np.float32))
    cam = cv2.warpPerspective(img, H, (w, h), flags=cv2.INTER_LINEAR, borderValue=255)
    cam = cv2.GaussianBlur(cam, (3, 3), 0.7)
    d = detect(cam, board, min_corners=12)
    assert d is not None and len(d) >= 30
    truth = project(transform_points(T_cam_board, board.corner_points()[d.ids]), K, intr.dist)
    err = np.linalg.norm(truth - d.corners, axis=1)
    assert np.median(err) < 0.3, np.median(err)
    # Downscaled detection, refined at full resolution, must be just as accurate.
    d2 = detect(cam, board, min_corners=12, downscale=0.5)
    assert d2 is not None
    truth2 = project(transform_points(T_cam_board, board.corner_points()[d2.ids]), K, intr.dist)
    assert np.median(np.linalg.norm(truth2 - d2.corners, axis=1)) < 0.3


def test_detections_npz_roundtrip(tmp_path):
    cd = CameraDetections("CAM_01", (6048, 4032), [Detection(3, [1, 2, 5], [[1, 2], [3, 4], [5, 6]]), Detection(7, [0], [[9, 9]])])
    p = tmp_path / "CAM_01.npz"
    cd.save(p)
    back = CameraDetections.load(p)
    assert back.camera_id == "CAM_01" and back.image_size == (6048, 4032)
    assert [d.frame for d in back.detections] == [3, 7]
    assert np.allclose(back.detections[0].corners, [[1, 2], [3, 4], [5, 6]])
