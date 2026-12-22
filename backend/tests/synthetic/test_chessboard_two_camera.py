"""Two cameras, one plain checkerboard, from pixels to world coordinates.

Everything runs on rendered images: cv2.findChessboardCorners / cornerSubPix,
cv2.calibrateCamera, solvePnP + bundle adjustment, and a world frame set by a
reference checkerboard hung at a measured, non-origin pose. The recovered
camera centres, rotations and the camera-to-camera transform are checked
against the ground truth used to render the images.
"""

import numpy as np
import pytest

from vrcs.calibration import synthetic as S
from vrcs.calibration.camera_model import Intrinsics
from vrcs.calibration.charuco import BoardSpec, detect
from vrcs.calibration.extrinsic import calibrate_extrinsics
from vrcs.calibration.intrinsic import CalibrationError, calibrate_intrinsics
from vrcs.calibration.transforms import camera_center, inv_T, rotation_angle_deg
from vrcs.calibration.world_frame import T_world_board_from_pose
from vrcs.spatial.geometry import all_pairs

BOARD = BoardSpec.chessboard("CB_9X6_60", 9, 6, 60.0)
SIZE = (1600, 1200)
F = 1300.0
K = np.array([[F, 0, 800.0], [0, F, 600.0], [0, 0, 1]])
TRUTH = {
    "CAM_L": S.look_at(np.array([-1.6, -2.4, 1.5]), np.array([0.0, 0.2, 1.0])),
    "CAM_R": S.look_at(np.array([1.4, -2.6, 1.3]), np.array([0.1, 0.2, 1.1])),
}
INTR = {c: Intrinsics(K=K, dist=np.zeros(5), image_size=SIZE) for c in TRUTH}
# Reference board hung facing the cameras, 0.6 m behind and right of the centre,
# turned 12 degrees about the vertical: nowhere near the world origin.
REF_POS, REF_ROT = (0.3, 0.6, 1.15), (90.0, 0.0, 12.0)
T_WORLD_REF = T_world_board_from_pose(BOARD, REF_POS, REF_ROT)


def shot(cam, T_world_board, seed):
    img = S.render_image([(BOARD, TRUTH[cam] @ T_world_board)], K, SIZE, seed=seed)
    return detect(img, BOARD, frame=seed)


@pytest.fixture(scope="module")
def calibrated():
    intr = {}
    for cam in TRUTH:
        dets = []
        for f, T_cam_board in enumerate(S.intrinsic_poses(INTR[cam], BOARD, n=20, seed=11, dist_range_m=(1.0, 2.2))):
            d = detect(S.render_image([(BOARD, T_cam_board)], K, SIZE, seed=f), BOARD, frame=f)
            if d is not None:
                dets.append(d)
        intr[cam] = calibrate_intrinsics(dets, BOARD, SIZE).intrinsics

    path = S.random_board_path(40, volume_m=(1.2, 1.0, 0.6), center_z=1.1, max_tilt_deg=20, seed=5,
                               face_azimuths_deg=[-90.0], azimuth_jitter_deg=10, board=BOARD)
    ext = {c: [] for c in TRUTH}
    for f, T_wb in path.items():
        for cam in TRUTH:
            d = shot(cam, T_wb, f)
            if d is not None:
                ext[cam].append(d)
    wr = {cam: [d] for cam in TRUTH if (d := shot(cam, T_WORLD_REF, 999)) is not None}
    res = calibrate_extrinsics(ext, intr, BOARD, world_ref_detections=wr, world_ref_T_world_board=T_WORLD_REF)
    return intr, ext, wr, res


def test_intrinsics_from_checkerboard_images(calibrated):
    intr = calibrated[0]
    for i in intr.values():
        assert i.rms_px < 0.3
        assert abs(i.K[0, 0] - F) / F < 0.005 and abs(i.K[1, 1] - F) / F < 0.005
        assert abs(i.K[0, 2] - 800) < 4 and abs(i.K[1, 2] - 600) < 4


def test_both_cameras_saw_shared_frames_and_the_reference(calibrated):
    _, ext, wr, res = calibrated
    shared = {d.frame for d in ext["CAM_L"]} & {d.frame for d in ext["CAM_R"]}
    assert len(shared) >= 8
    assert set(wr) == set(TRUTH)
    assert res.world_defined_by == "world_ref"
    assert res.ba.mean_px < 0.3


def test_camera_positions_and_rotations_in_world(calibrated):
    res = calibrated[3]
    for cam, T_true in TRUTH.items():
        T = res.cameras[cam].T_cam_world
        err_mm = np.linalg.norm(camera_center(T) - camera_center(T_true)) * 1000
        assert err_mm < 15, (cam, err_mm)
        assert rotation_angle_deg(T[:3, :3], T_true[:3, :3]) < 0.3
        # C = -R^T t
        assert np.allclose(camera_center(T), -T[:3, :3].T @ T[:3, 3])
    assert np.allclose(res.world_ref_T_world_board, T_WORLD_REF, atol=1e-9)


def test_camera_to_camera_transform(calibrated):
    res = calibrated[3]
    est = {c: e.T_cam_world for c, e in res.cameras.items()}
    # T_cam_L_to_cam_R = T_world_to_cam_R @ T_cam_L_to_world
    T_R_L = est["CAM_R"] @ inv_T(est["CAM_L"])
    T_R_L_true = TRUTH["CAM_R"] @ inv_T(TRUTH["CAM_L"])
    assert np.linalg.norm(T_R_L[:3, 3] - T_R_L_true[:3, 3]) * 1000 < 5
    assert rotation_angle_deg(T_R_L[:3, :3], T_R_L_true[:3, :3]) < 0.1
    (pair,) = all_pairs(est)
    assert np.allclose(np.array(pair["T_b_a"]), T_R_L)
    base_true = np.linalg.norm(camera_center(TRUTH["CAM_L"]) - camera_center(TRUTH["CAM_R"])) * 1000
    assert abs(pair["baseline_mm"] - base_true) < 5


def test_reference_pose_is_not_assumed_at_origin(calibrated):
    intr, ext, wr, good = calibrated
    naive = calibrate_extrinsics(ext, intr, BOARD, world_ref_detections=wr)
    off = np.linalg.norm(camera_center(naive.cameras["CAM_L"].T_cam_world) - camera_center(good.cameras["CAM_L"].T_cam_world))
    assert off > 0.5


def test_symmetric_checkerboard_is_refused(calibrated):
    intr, ext = calibrated[0], calibrated[1]
    with pytest.raises(CalibrationError) as e:
        calibrate_extrinsics(ext, intr, BoardSpec.chessboard("SYM", 8, 6, 60.0))
    assert e.value.code == "AMBIGUOUS_BOARD"
