"""Synthetic rigs with known ground truth (spec 14, Level 1; NFR-13).

A 16-camera ring with known K, distortion and poses; board corners are
rendered for a random board path with Gaussian pixel noise and random
dropout. Everything is seeded so tests are reproducible.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from .camera_model import Intrinsics, project
from .charuco import BoardSpec, Detection
from .transforms import inv_T, make_T, rodrigues, transform_points
from .world_frame import T_world_board_for_world_ref

DEFAULT_BOARD = BoardSpec("CHARUCO_A1_V1", 12, 9, 60.0, 45.0, "DICT_5X5_1000")
IMAGE_SIZE = (6048, 4032)


def look_at(center: np.ndarray, target: np.ndarray, up: np.ndarray = np.array([0.0, 0.0, 1.0])) -> np.ndarray:
    """T_cam_world for an OpenCV camera at ``center`` looking at ``target`` (z forward, y down)."""
    z = target - center
    z = z / np.linalg.norm(z)
    x = np.cross(z, up)
    if np.linalg.norm(x) < 1e-9:
        x = np.array([1.0, 0.0, 0.0])
    x = x / np.linalg.norm(x)
    y = np.cross(z, x)
    R = np.stack([x, y, z])  # rows: camera axes in world coordinates
    return make_T(R, -R @ center)


@dataclass
class SyntheticRig:
    cameras: List[str]
    intrinsics: Dict[str, Intrinsics]
    T_cam_world: Dict[str, np.ndarray]
    board: BoardSpec = DEFAULT_BOARD

    def copy_with_motion(self, camera_id: str, dt_m: Sequence[float], drot_deg: float, axis: Sequence[float] = (0, 0, 1)) -> "SyntheticRig":
        """Move one camera: shift its centre by ``dt_m`` and turn it ``drot_deg`` about ``axis`` (camera frame)."""
        T = dict(self.T_cam_world)
        T_old = T[camera_id]
        C = -T_old[:3, :3].T @ T_old[:3, 3] + np.asarray(dt_m, dtype=float)
        a = np.asarray(axis, dtype=float)
        R_delta = rodrigues(a / np.linalg.norm(a) * np.radians(drot_deg))
        R = R_delta @ T_old[:3, :3]
        T[camera_id] = make_T(R, -R @ C)
        return SyntheticRig(self.cameras, self.intrinsics, T, self.board)


def make_ring_rig(
    n: int = 16,
    radius_m: float = 3.0,
    heights_m: Tuple[float, float] = (1.0, 2.2),
    target: Tuple[float, float, float] = (0.0, 0.0, 1.0),
    f_px: float = 4200.0,
    image_size: Tuple[int, int] = IMAGE_SIZE,
    dist: Sequence[float] = (-0.08, 0.05, 0.0004, -0.0003, -0.01),
    seed: int = 0,
    board: BoardSpec = DEFAULT_BOARD,
) -> SyntheticRig:
    """Two interleaved rings (A and B) of cameras looking at the volume centre."""
    rng = np.random.default_rng(seed)
    cams, intr, T = [], {}, {}
    w, h = image_size
    for i in range(n):
        cid = f"CAM_{i + 1:02d}"
        ring_b = i >= n // 2
        az = np.radians((i % (n // 2)) * 360.0 / (n // 2) + (22.5 if ring_b else 0.0))
        C = np.array([radius_m * np.cos(az), radius_m * np.sin(az), heights_m[1] if ring_b else heights_m[0]])
        T[cid] = look_at(C, np.asarray(target, dtype=float) + rng.normal(0, 0.05, 3))
        f = f_px * (1 + rng.normal(0, 0.01))
        K = np.array([[f, 0, w / 2 + rng.normal(0, 15)], [0, f * (1 + rng.normal(0, 0.001)), h / 2 + rng.normal(0, 15)], [0, 0, 1]])
        d = np.asarray(dist, dtype=float) * (1 + rng.normal(0, 0.1, len(dist)))
        intr[cid] = Intrinsics(K=K, dist=d, image_size=image_size)
        cams.append(cid)
    return SyntheticRig(cams, intr, T, board)


def render_detection(
    T_cam_board: np.ndarray,
    intr: Intrinsics,
    board: BoardSpec,
    frame: int,
    rng: np.random.Generator,
    noise_px: float = 0.3,
    dropout: float = 0.02,
    min_corners: int = 12,
    max_view_angle_deg: float = 70.0,
    margin_px: float = 5.0,
) -> Optional[Detection]:
    """What a detector would return: visible, in-image corners with noise and dropout."""
    X = board.corner_points()
    Xc = transform_points(T_cam_board, X)
    if np.any(Xc[:, 2] <= 0.05):
        return None
    # The board is only detectable from its printed face (-Z side of the board frame).
    normal_cam = T_cam_board[:3, :3] @ np.array([0.0, 0.0, -1.0])
    to_cam = -transform_points(T_cam_board, board.center_point()[None])[0]
    cosang = float(normal_cam @ to_cam / np.linalg.norm(to_cam))
    if cosang < np.cos(np.radians(max_view_angle_deg)):
        return None
    uv = project(Xc, intr.K, intr.dist)
    w, h = intr.image_size
    ok = (uv[:, 0] > margin_px) & (uv[:, 0] < w - margin_px) & (uv[:, 1] > margin_px) & (uv[:, 1] < h - margin_px)
    if board.is_chessboard:  # findChessboardCorners finds the whole grid or nothing
        if not ok.all():
            return None
    else:
        ok &= rng.random(len(uv)) >= dropout
    if ok.sum() < min_corners:
        return None
    ids = np.nonzero(ok)[0]
    return Detection(frame, ids, uv[ok] + rng.normal(0, noise_px, (len(ids), 2)))


def random_board_path(
    n_frames: int,
    volume_m: Tuple[float, float, float] = (2.4, 2.4, 1.6),
    center_z: float = 1.0,
    max_tilt_deg: float = 35.0,
    seed: int = 1,
    face_azimuths_deg: Optional[Sequence[float]] = None,
    azimuth_jitter_deg: float = 15.0,
    board: BoardSpec = DEFAULT_BOARD,
) -> Dict[int, np.ndarray]:
    """T_world_board for a board carried through the volume, roughly upright.

    The printed face points at a random azimuth, or (``face_azimuths_deg``)
    near one of the given directions: what an operator does to show the board
    to two neighbouring cameras at once.
    """
    rng = np.random.default_rng(seed)
    out = {}
    for f in range(n_frames):
        c = np.array([
            rng.uniform(-volume_m[0] / 2, volume_m[0] / 2),
            rng.uniform(-volume_m[1] / 2, volume_m[1] / 2),
            center_z + rng.uniform(-volume_m[2] / 2, volume_m[2] / 2),
        ])
        if face_azimuths_deg:
            az = np.radians(rng.choice(np.asarray(face_azimuths_deg, dtype=float)) + rng.uniform(-azimuth_jitter_deg, azimuth_jitter_deg))
        else:
            az = rng.uniform(0, 2 * np.pi)
        face = np.array([np.cos(az), np.sin(az), 0.0])  # printed face points this way
        # Board frame: X horizontal, Y down the board, Z into the board (= -face).
        z = -face
        x = np.cross(np.array([0.0, 0.0, 1.0]), z)
        x /= np.linalg.norm(x)
        y = np.cross(z, x)
        R = np.stack([x, y, z], axis=1)  # columns: board axes in world
        tilt = rodrigues(rng.normal(0, 1, 3) / np.sqrt(3) * np.radians(rng.uniform(0, max_tilt_deg)))
        R = tilt @ R
        t = c - R @ board.center_point()
        out[f] = make_T(R, t)
    return out


def observe(
    rig: SyntheticRig,
    T_world_board: Dict[int, np.ndarray],
    noise_px: float = 0.3,
    dropout: float = 0.02,
    seed: int = 2,
    board: Optional[BoardSpec] = None,
    min_corners: int = 12,
) -> Dict[str, List[Detection]]:
    rng = np.random.default_rng(seed)
    board = board or rig.board
    out: Dict[str, List[Detection]] = {c: [] for c in rig.cameras}
    for f, T_wb in sorted(T_world_board.items()):
        for c in rig.cameras:
            d = render_detection(rig.T_cam_world[c] @ T_wb, rig.intrinsics[c], board, f, rng, noise_px, dropout, min_corners)
            if d is not None:
                out[c].append(d)
    return out


def world_ref_pose(board: BoardSpec = DEFAULT_BOARD, z_offset_m: float = 0.0) -> np.ndarray:
    """Ground-truth T_world_board of a board lying face up at the origin (world_ref session)."""
    return T_world_board_for_world_ref(board, z_offset_m)


def verification_targets(
    center: Tuple[float, float, float] = (0.0, 0.0, 1.0),
    n_faces: int = 8,
    radius_m: float = 0.9,
    phase_deg: float = 22.5,
    include_floor: bool = True,
    base: BoardSpec = DEFAULT_BOARD,
) -> List[Tuple[str, BoardSpec, np.ndarray]]:
    """A verification tower: ``n_faces`` upright boards facing outward around the
    volume centre, plus one flat on the floor. Each board has its own marker-id
    range. Returns (target_id, board, T_world_board) per target.

    The layout is chosen so every camera of the ring sees at least two boards
    that are not coplanar. A camera that sees a single board head-on gets a
    poorly conditioned pose (several mm of noise), see ``verify``.
    """
    out = []
    n_markers = (base.squares_x * base.squares_y) // 2
    for k in range(n_faces):
        a = np.radians(phase_deg + k * 360.0 / n_faces)
        face = np.array([np.cos(a), np.sin(a), 0.0])
        z = -face
        x = np.cross(np.array([0.0, 0.0, 1.0]), z)
        x /= np.linalg.norm(x)
        y = np.cross(z, x)
        R = np.stack([x, y, z], axis=1)
        b = BoardSpec(f"VERIFY_{k + 1}", base.squares_x, base.squares_y, base.square_mm, base.marker_mm, base.dictionary, marker_id_offset=(k + 1) * n_markers)
        c = np.asarray(center, dtype=float) + radius_m * face
        out.append((b.board_id, b, make_T(R, c - R @ b.center_point())))
    if include_floor:
        b = BoardSpec("VERIFY_FLOOR", base.squares_x, base.squares_y, base.square_mm, base.marker_mm, base.dictionary, marker_id_offset=(n_faces + 1) * n_markers)
        out.append((b.board_id, b, T_world_board_for_world_ref(b)))
    return out


def intrinsic_poses(
    intr: Intrinsics,
    board: BoardSpec = DEFAULT_BOARD,
    n: int = 60,
    seed: int = 3,
    dist_range_m: Tuple[float, float] = (1.2, 3.0),
    min_corners: int = 12,
) -> List[np.ndarray]:
    """T_cam_board for an intrinsic session: board waved in front of one camera,
    across the image and tilted 10-50 degrees, every pose fully in view."""
    rng = np.random.default_rng(seed)
    out: List[np.ndarray] = []
    K = intr.K
    w, h = intr.image_size
    tries = 0
    probe = np.random.default_rng(0)
    while len(out) < n and tries < n * 50:
        tries += 1
        depth = rng.uniform(*dist_range_m)
        u, v = rng.uniform(0.15 * w, 0.85 * w), rng.uniform(0.15 * h, 0.85 * h)
        c = depth * np.linalg.inv(K) @ np.array([u, v, 1.0])
        R = rodrigues(rng.normal(0, 1, 3) / np.sqrt(3) * np.radians(rng.uniform(10, 50)))
        T_cam_board = make_T(R, c - R @ board.center_point())
        if render_detection(T_cam_board, intr, board, 0, probe, 0.0, 0.0, min_corners) is not None:
            out.append(T_cam_board)
    return out


def intrinsic_views(
    intr: Intrinsics,
    board: BoardSpec = DEFAULT_BOARD,
    n: int = 60,
    seed: int = 3,
    noise_px: float = 0.3,
    dropout: float = 0.02,
    dist_range_m: Tuple[float, float] = (1.2, 3.0),
) -> List[Detection]:
    """An intrinsic session as detections (see ``intrinsic_poses``)."""
    rng = np.random.default_rng(seed + 1000)
    out: List[Detection] = []
    for f, T in enumerate(intrinsic_poses(intr, board, n, seed, dist_range_m)):
        d = render_detection(T, intr, board, f, rng, noise_px, dropout)
        if d is not None:
            out.append(d)
    return out


def render_image(
    boards: Sequence[Tuple[BoardSpec, np.ndarray]],
    K: np.ndarray,
    image_size: Tuple[int, int],
    px_per_square: int = 80,
    background: int = 90,
    noise_sigma: float = 2.0,
    seed: int = 0,
) -> np.ndarray:
    """Grey image of one or more boards (board, T_cam_board) seen by a distortion-free camera.

    Used to make realistic test and demo frames: the detector, QC and the whole
    pipeline then run on pixels, not on synthetic corner lists.
    """
    import cv2

    w, h = image_size
    img = np.full((h, w), background, np.uint8)
    for board, T in boards:
        # Skip boards behind the camera or seen from the back.
        if (T[:3, :3] @ np.array([0.0, 0.0, -1.0])) @ (-(T[:3, :3] @ board.center_point() + T[:3, 3])) <= 0:
            continue
        # Printed ink and paper under good light: no clipped pixels (QC rejects clipping).
        tex = (28 + board.render(px_per_square, margin_px=px_per_square // 2).astype(np.float64) * (190 / 255)).astype(np.uint8)
        s = board.square_m / px_per_square
        m = px_per_square // 2
        th, tw = tex.shape[:2]
        corners_px = np.array([[0, 0], [tw, 0], [tw, th], [0, th]], dtype=np.float64)
        X = np.c_[(corners_px - m) * s, np.zeros(4)]
        Xc = transform_points(T, X)
        if np.any(Xc[:, 2] <= 0.05):
            continue
        dst = (Xc[:, :2] / Xc[:, 2:3]) @ K[:2, :2].T + K[:2, 2]
        H = cv2.getPerspectiveTransform((corners_px - 0.5).astype(np.float32), dst.astype(np.float32))
        warped = cv2.warpPerspective(tex, H, (w, h), flags=cv2.INTER_LINEAR, borderValue=0)
        mask = cv2.warpPerspective(np.full_like(tex, 255), H, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)
        img = np.where(mask > 0, warped, img)
    img = cv2.GaussianBlur(img, (3, 3), 0.6)
    if noise_sigma > 0:
        rng = np.random.default_rng(seed)
        img = np.clip(img.astype(np.float64) + rng.normal(0, noise_sigma, img.shape), 0, 255).astype(np.uint8)
    return img


def camera_centers(rig: SyntheticRig) -> Dict[str, np.ndarray]:
    return {c: -T[:3, :3].T @ T[:3, 3] for c, T in rig.T_cam_world.items()}


def T_board_world(T_world_board: np.ndarray) -> np.ndarray:
    return inv_T(T_world_board)
