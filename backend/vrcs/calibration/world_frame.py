"""Lab world frame (spec 8.5, FR-17).

Convention fixed for the whole project: right-handed, metres internally,
Z up, origin at the capture-volume centre, X toward the rig's front marker.

The world_ref session lays the board flat at the volume centre with its X
edge along the floor's X mark. The board frame (origin at the board's outer
corner, X along the squares_x edge, Z = X x Y pointing *into* the board) is
shifted by half the board size so the origin is the board centre, then
turned 180 degrees about X so Z points up out of the floor.
"""

from __future__ import annotations

from typing import Dict, Mapping, Optional, Sequence

import numpy as np

from .charuco import BoardSpec
from .transforms import inv_T, make_T

FLIP_X = np.diag([1.0, -1.0, -1.0])


def T_world_board_for_world_ref(board: BoardSpec, z_offset_m: float = 0.0) -> np.ndarray:
    """World pose of a world_ref board lying face up at the origin.

    ``z_offset_m`` lifts the origin from the board surface, e.g. a negative
    board thickness puts the origin on the floor itself.
    """
    c = board.center_point()
    t = -FLIP_X @ c + np.array([0.0, 0.0, -z_offset_m])
    return make_T(FLIP_X, t)


def _rot_xyz(rotation_deg: Sequence[float]) -> np.ndarray:
    rx, ry, rz = np.radians(np.asarray(rotation_deg, dtype=float))
    cx, sx, cy, sy, cz, sz = np.cos(rx), np.sin(rx), np.cos(ry), np.sin(ry), np.cos(rz), np.sin(rz)
    Rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
    Ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
    Rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
    return Rz @ Ry @ Rx


def T_world_board_from_pose(board: BoardSpec, position_m: Sequence[float] = (0.0, 0.0, 0.0),
                            rotation_deg: Sequence[float] = (0.0, 0.0, 0.0)) -> np.ndarray:
    """World pose of a reference board from its *measured* placement in the lab.

    The placement describes the board's face frame: origin at the board
    centre, x along a row of squares (from corner 0 toward corner 1), z out of
    the printed face, y = z x x. ``position_m`` is that centre in world metres;
    ``rotation_deg`` = (rx, ry, rz) turns the face frame from "lying face up,
    x along world X" about world X, then Y, then Z (R = Rz Ry Rx).

    Zero pose = the board face up at the origin (``T_world_board_for_world_ref``).
    A board hung on the wall at world Y = +1.5 m, facing the volume centre
    (face normal -Y) with its rows along +X, centre 1 m up: position
    (0, 1.5, 1.0), rotation (90, 0, 0).
    """
    c = board.center_point()
    T_world_face = make_T(_rot_xyz(rotation_deg), np.asarray(position_m, dtype=float))
    return T_world_face @ make_T(FLIP_X, -FLIP_X @ c)


def T_world_ref_from_board(T_ref_board: np.ndarray, board: BoardSpec, z_offset_m: float = 0.0,
                           T_world_board: Optional[np.ndarray] = None) -> np.ndarray:
    """Given the world_ref board pose in the reference frame, return T_world_ref.

    ``T_world_board`` is the board's known world pose; when omitted the board
    is taken to lie face up at the origin.
    """
    if T_world_board is None:
        T_world_board = T_world_board_for_world_ref(board, z_offset_m)
    return T_world_board @ inv_T(T_ref_board)


def to_world(T_cam_ref: Mapping[str, np.ndarray], T_world_ref: np.ndarray) -> Dict[str, np.ndarray]:
    """Re-express every camera pose in the world frame: T_cam_world = T_cam_ref @ T_ref_world."""
    T_ref_world = inv_T(T_world_ref)
    return {c: T @ T_ref_world for c, T in T_cam_ref.items()}


WORLD_FRAME_INFO = {"units": "m", "up": "+Z", "origin": "capture volume centre", "handedness": "right"}
