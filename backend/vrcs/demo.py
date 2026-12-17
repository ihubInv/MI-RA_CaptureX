"""Rendered demo dataset: try the whole workflow (and the dashboard) before the rig is wired.

    python -m vrcs.cli demo-data --out demo_data --cameras 4

writes one folder per session type, each with CAM_xx sub-folders of PNG
frames, plus truth.json with the ground-truth intrinsics and poses:

    intrinsic/  extrinsic/  world_ref/  verification/  verification_moved/
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

from .calibration import synthetic as S
from .calibration.camera_model import Intrinsics
from .calibration.charuco import BoardSpec

# The demo renders at 1600x1200, a quarter of the PYXIS 6K width, so it uses a
# coarser board than the lab's A1 board to stay detectable at oblique angles.
DEMO_BOARD = BoardSpec("DEMO_8X6_100", 8, 6, 100.0, 75.0, "DICT_4X4_250", material="synthetic")


def demo_rig(n: int = 4, image_size: Tuple[int, int] = (1600, 1200), f_px: float = 1250.0, seed: int = 7) -> S.SyntheticRig:
    rng = np.random.default_rng(seed)
    cams, intr, T = [], {}, {}
    w, h = image_size
    for i in range(n):
        cid = f"CAM_{i + 1:02d}"
        az = np.radians(i * 360.0 / n)
        C = np.array([2.2 * np.cos(az), 2.2 * np.sin(az), 1.5 + 0.3 * (-1) ** i])
        T[cid] = S.look_at(C, np.array([0.0, 0.0, 0.8]) + rng.normal(0, 0.03, 3))
        f = f_px * (1 + rng.normal(0, 0.01))
        K = np.array([[f, 0, w / 2 + rng.normal(0, 6)], [0, f, h / 2 + rng.normal(0, 6)], [0, 0, 1]])
        intr[cid] = Intrinsics(K=K, dist=np.zeros(5), image_size=image_size)
        cams.append(cid)
    return S.SyntheticRig(cams, intr, T, DEMO_BOARD)


def _write(out: Path, cam: str, frame: int, img: np.ndarray) -> None:
    d = out / cam
    d.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(d / f"{frame:06d}.png"), img)


def _render_world(rig: S.SyntheticRig, out: Path, boards_world: List[Tuple[BoardSpec, np.ndarray]], frame: int, seed: int) -> None:
    for k, cam in enumerate(rig.cameras):
        pairs = [(b, rig.T_cam_world[cam] @ T_wb) for b, T_wb in boards_world]
        _write(out, cam, frame, S.render_image(pairs, rig.intrinsics[cam].K, rig.intrinsics[cam].image_size, seed=seed * 100 + k))


def make_demo_dataset(
    out: Path,
    n_cameras: int = 4,
    n_intrinsic: int = 14,
    n_extrinsic: int = 30,
    moved_camera: Optional[str] = "CAM_02",
    moved_mm: float = 10.0,
    seed: int = 7,
) -> Dict[str, Any]:
    out = Path(out)
    rig = demo_rig(n_cameras, seed=seed)
    board = DEMO_BOARD
    # Intrinsic session: the board close to each camera in turn.
    for cam in rig.cameras:
        poses = S.intrinsic_poses(rig.intrinsics[cam], board, n_intrinsic, seed=int(cam[-2:]) * 31, dist_range_m=(1.0, 2.0))
        for f, T in enumerate(poses, start=1):
            _write(out / "intrinsic", cam, f, S.render_image([(board, T)], rig.intrinsics[cam].K, rig.intrinsics[cam].image_size, seed=f))
    # Extrinsic session: one board carried through the volume, every camera saving every frame.
    # Like an operator would, face the board between two neighbouring cameras so both see it.
    between = [(k + 0.5) * 360.0 / n_cameras for k in range(n_cameras)]
    path = S.random_board_path(n_extrinsic, volume_m=(1.0, 1.0, 0.6), center_z=0.9, max_tilt_deg=20, seed=seed + 1,
                               face_azimuths_deg=between, azimuth_jitter_deg=10.0, board=board)
    for f, T_wb in sorted(path.items()):
        _render_world(rig, out / "extrinsic", [(board, T_wb)], f + 1, seed + f)
    # World reference: board flat at the volume centre.
    for f in (1, 2):
        _render_world(rig, out / "world_ref", [(board, S.world_ref_pose(board))], f, seed + 500 + f)
    # Verification tower (one board per face; each camera sees two).
    targets = S.verification_targets(center=(0.0, 0.0, 0.8), n_faces=4, radius_m=0.5, phase_deg=45.0, include_floor=False, base=board)
    tw = [(b, T) for _tid, b, T in targets]
    for f in (1, 2, 3):
        _render_world(rig, out / "verification", tw, f, seed + 700 + f)
    moved_rig = rig
    if moved_camera:
        moved_rig = rig.copy_with_motion(moved_camera, [moved_mm / 1000.0, 0.0, 0.0], 0.3, axis=(0, 1, 0))
        for f in (1, 2, 3):
            _render_world(moved_rig, out / "verification_moved", tw, f, seed + 900 + f)
    truth = {
        "cameras": {
            c: {"K": rig.intrinsics[c].K.tolist(), "T_cam_world": rig.T_cam_world[c].tolist(), "image_size": list(rig.intrinsics[c].image_size)}
            for c in rig.cameras
        },
        "board": board.to_dict(),
        "targets": [{"target_id": tid, "board": b.to_dict(), "T_world_board": T.tolist()} for tid, b, T in targets],
        "moved": {"camera": moved_camera, "mm": moved_mm, "deg": 0.3} if moved_camera else None,
    }
    (out / "truth.json").write_text(json.dumps(truth, indent=2), encoding="utf-8")
    return truth
