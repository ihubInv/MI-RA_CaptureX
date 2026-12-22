"""Calibration board definition and corner detection (spec 8.1, 8.2; FR-10, FR-11).

Two kinds of board, one corner numbering:

* ChArUco: OpenCV >= 4.7 ArUco API (``cv2.aruco.CharucoDetector``); partial
  views work because every corner is identified by its markers.
* Plain checkerboard (``dictionary == "CHESSBOARD"``): ``cv2.findChessboardCorners``
  then ``cv2.cornerSubPix``. The whole inner-corner grid must be in view. The
  corners are put in board order (see ``detect_chessboard``) so that every
  camera numbers them the same way.

Either way corner ``id = row * (squares_x - 1) + col`` sits at
((col+1)*s, (row+1)*s, 0) in the board frame, so intrinsic and extrinsic
calibration, monitoring and spatial sync work on both unchanged. The
deprecated ``calibrateCameraCharuco`` path is never used: calibration calls
``cv2.calibrateCamera`` directly.
"""

from __future__ import annotations

import os
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import numpy as np
import yaml

try:  # The engine must stay importable for pure-math use without OpenCV.
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None  # type: ignore[assignment]


CHESSBOARD = "CHESSBOARD"


@dataclass(frozen=True)
class BoardSpec:
    """Physical board. Sizes are the *measured* values, in millimetres.

    A plain checkerboard is stored with ``dictionary = "CHESSBOARD"``,
    ``squares_x/y`` = inner corners + 1 and ``marker_mm = 0``; build one with
    ``BoardSpec.chessboard``. Square (i, j) (column i, row j, from the board's
    origin corner) is black when i + j is even.
    """

    board_id: str
    squares_x: int
    squares_y: int
    square_mm: float
    marker_mm: float
    dictionary: str
    version: int = 1
    # First ArUco marker id on the board. Boards used together (several
    # verification targets, or two boards for a scale check) need
    # non-overlapping id ranges so each detection belongs to one board.
    marker_id_offset: int = 0
    material: str = ""
    measured_on: str = ""
    measured_by: str = ""

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "BoardSpec":
        """Also reads a checkerboard written as {board_id, inner_cols, inner_rows, square_mm}."""
        if "inner_cols" in d and "inner_rows" in d:
            d = {**d, "squares_x": int(d["inner_cols"]) + 1, "squares_y": int(d["inner_rows"]) + 1,
                 "marker_mm": 0.0, "dictionary": CHESSBOARD}
        keys = cls.__dataclass_fields__.keys()
        clean = {k: d[k] for k in keys if k in d}
        if "measured_on" in clean:
            clean["measured_on"] = str(clean["measured_on"])
        return cls(**clean)

    @classmethod
    def from_yaml(cls, path: str | os.PathLike[str]) -> "BoardSpec":
        with open(path, "r", encoding="utf-8") as f:
            return cls.from_dict(yaml.safe_load(f))

    @classmethod
    def chessboard(cls, board_id: str, inner_cols: int, inner_rows: int, square_mm: float, **kw: Any) -> "BoardSpec":
        """Plain checkerboard from its inner-corner counts (OpenCV ``patternSize = (cols, rows)``)."""
        return cls(board_id, int(inner_cols) + 1, int(inner_rows) + 1, float(square_mm), 0.0, CHESSBOARD, **kw)

    def to_dict(self) -> Dict[str, Any]:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}

    @property
    def is_chessboard(self) -> bool:
        return self.dictionary == CHESSBOARD

    @property
    def inner_corners(self) -> Tuple[int, int]:
        """(columns, rows) of inner corners: OpenCV's ``patternSize``."""
        return self.squares_x - 1, self.squares_y - 1

    @property
    def orientation_ambiguous(self) -> bool:
        """A checkerboard looks the same turned 180 degrees when inner columns + rows is even:
        then two cameras can number its corners in opposite orders. Use e.g. 9 x 6, not 8 x 6."""
        c, r = self.inner_corners
        return self.is_chessboard and (c + r) % 2 == 0

    def validate(self) -> None:
        """Raise ValueError (or OpenCV's error) when the board cannot be used."""
        if self.squares_x < 3 or self.squares_y < 3:
            raise ValueError("a board needs at least 2 x 2 inner corners")
        if self.square_mm <= 0:
            raise ValueError("square size must be positive")
        if not self.is_chessboard:
            self.make_cv_board()

    @property
    def n_corners(self) -> int:
        return (self.squares_x - 1) * (self.squares_y - 1)

    @property
    def square_m(self) -> float:
        return self.square_mm / 1000.0

    @property
    def size_m(self) -> Tuple[float, float]:
        return self.squares_x * self.square_m, self.squares_y * self.square_m

    def corner_points(self) -> np.ndarray:
        """3D positions (metres, board frame, z=0) of every ChArUco corner, indexed by id.

        Matches OpenCV's ``CharucoBoard.getChessboardCorners()``: id = row * (sx-1) + col,
        position ((col+1)*s, (row+1)*s, 0), origin at the board's outer corner.
        """
        nx, ny = self.squares_x - 1, self.squares_y - 1
        s = self.square_m
        ii, jj = np.meshgrid(np.arange(ny), np.arange(nx), indexing="ij")
        pts = np.stack([(jj.ravel() + 1) * s, (ii.ravel() + 1) * s, np.zeros(nx * ny)], axis=1)
        return pts.astype(np.float64)

    def center_point(self) -> np.ndarray:
        w, h = self.size_m
        return np.array([w / 2.0, h / 2.0, 0.0])

    def make_cv_board(self) -> Any:
        if cv2 is None:
            raise RuntimeError("OpenCV is required for detection")
        if self.is_chessboard:
            raise ValueError("a plain checkerboard has no ArUco board")
        d = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, self.dictionary))
        n_markers = (self.squares_x * self.squares_y) // 2
        ids = np.arange(self.marker_id_offset, self.marker_id_offset + n_markers, dtype=np.int32)
        return cv2.aruco.CharucoBoard((self.squares_x, self.squares_y), self.square_m, self.marker_mm / 1000.0, d, ids)

    def render(self, px_per_square: int = 100, margin_px: int = 0) -> np.ndarray:
        """Image of the board (for printing, and for synthetic detection tests)."""
        if self.is_chessboard:
            # Pixel (u, v) shows board point (u, v) * square / px_per_square: image x = board X.
            ii, jj = np.meshgrid(np.arange(self.squares_x * px_per_square) // px_per_square,
                                 np.arange(self.squares_y * px_per_square) // px_per_square)
            img = np.where((ii + jj) % 2 == 0, 0, 255).astype(np.uint8)
            return cv2.copyMakeBorder(img, margin_px, margin_px, margin_px, margin_px, cv2.BORDER_CONSTANT, value=255) if margin_px else img
        board = self.make_cv_board()
        size = (self.squares_x * px_per_square + 2 * margin_px, self.squares_y * px_per_square + 2 * margin_px)
        return board.generateImage(size, marginSize=margin_px, borderBits=1)


@dataclass
class Detection:
    """ChArUco corners seen in one frame by one camera."""

    frame: int
    ids: np.ndarray  # (N,) int32 corner ids
    corners: np.ndarray  # (N, 2) float64 pixel coordinates

    def __post_init__(self) -> None:
        self.ids = np.asarray(self.ids, dtype=np.int32).ravel()
        self.corners = np.asarray(self.corners, dtype=np.float64).reshape(-1, 2)

    def __len__(self) -> int:
        return int(self.ids.size)

    def object_points(self, board: BoardSpec) -> np.ndarray:
        return board.corner_points()[self.ids]


@dataclass
class CameraDetections:
    """All detections for one camera in one session, plus the image size."""

    camera_id: str
    image_size: Tuple[int, int]  # (width, height)
    detections: List[Detection] = field(default_factory=list)

    def by_frame(self) -> Dict[int, Detection]:
        return {d.frame: d for d in self.detections}

    def save(self, path: str | os.PathLike[str]) -> None:
        """One .npz per camera (spec 7, folder layout)."""
        frames = np.array([d.frame for d in self.detections], dtype=np.int64)
        counts = np.array([len(d) for d in self.detections], dtype=np.int64)
        ids = np.concatenate([d.ids for d in self.detections]) if self.detections else np.zeros(0, np.int32)
        corners = (
            np.concatenate([d.corners for d in self.detections]) if self.detections else np.zeros((0, 2))
        )
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(
            path,
            camera_id=np.array(self.camera_id),
            image_size=np.array(self.image_size, dtype=np.int64),
            frames=frames,
            counts=counts,
            ids=ids,
            corners=corners,
        )

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> "CameraDetections":
        z = np.load(path, allow_pickle=False)
        dets: List[Detection] = []
        off = 0
        for f, c in zip(z["frames"], z["counts"]):
            dets.append(Detection(int(f), z["ids"][off : off + c], z["corners"][off : off + c]))
            off += int(c)
        w, h = (int(v) for v in z["image_size"])
        return cls(str(z["camera_id"]), (w, h), dets)


def _to_gray(img: np.ndarray) -> np.ndarray:
    if img.ndim == 2:
        gray = img
    else:
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    if gray.dtype != np.uint8:
        # 16-bit PNG frames: scale to 8 bits for the ArUco detector.
        gray = cv2.convertScaleAbs(gray, alpha=255.0 / float(np.iinfo(gray.dtype).max))
    return gray


def detect(
    img: np.ndarray,
    board: BoardSpec,
    min_corners: int = 12,
    downscale: float = 1.0,
    frame: int = 0,
    _cv_board: Any = None,
) -> Optional[Detection]:
    """Detect ChArUco corners; returns None when fewer than ``min_corners`` are found.

    With ``downscale < 1`` detection runs on a reduced image for speed and the
    corners are then refined with ``cornerSubPix`` at full resolution (spec 7).
    """
    if cv2 is None:
        raise RuntimeError("OpenCV is required for detection")
    gray = _to_gray(img)
    if board.is_chessboard:
        d = detect_chessboard(gray, board, downscale, frame)
        return d if d is not None and len(d) >= min_corners else None
    cv_board = _cv_board if _cv_board is not None else board.make_cv_board()
    det = cv2.aruco.CharucoDetector(cv_board)
    small = gray
    if downscale < 1.0:
        small = cv2.resize(gray, None, fx=downscale, fy=downscale, interpolation=cv2.INTER_AREA)
    ch_corners, ch_ids, _, _ = det.detectBoard(small)
    if ch_ids is None or len(ch_ids) < min_corners:
        return None
    ch_corners = ch_corners.astype(np.float32).reshape(-1, 1, 2)
    if downscale < 1.0:
        ch_corners = ch_corners / np.float32(downscale)
    # Window scales with square size in the image; 5 px is the spec default at full res.
    crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 50, 1e-4)
    cv2.cornerSubPix(gray, ch_corners, (5, 5), (-1, -1), crit)
    return Detection(frame, ch_ids.ravel(), ch_corners.reshape(-1, 2))


def _patch_mean(gray: np.ndarray, p: np.ndarray, r: int) -> float:
    h, w = gray.shape[:2]
    x, y = int(round(p[0])), int(round(p[1]))
    return float(gray[max(0, y - r): min(h, y + r + 1), max(0, x - r): min(w, x + r + 1)].mean())


def _board_order(gray: np.ndarray, grid: np.ndarray, board: BoardSpec) -> Optional[np.ndarray]:
    """Put a (rows, cols, 2) corner grid from findChessboardCorners into board order.

    OpenCV may start the grid at any end. Board order is the one where
    (a) board X (along a row) then board Y (down the columns) turn the same
        way as image x then y, as for any board seen from its printed side, and
    (b) the square between corners 0, 1, cols and cols+1 is black.
    (a) removes the mirrored orders; (b) the 180-degree one, which needs
    inner cols + rows odd. A symmetric board keeps the order whose corner 0
    is nearest the image's top left (one camera only; see orientation_ambiguous).
    """
    rows, cols = grid.shape[:2]
    cands = [grid, grid[::-1, ::-1], grid[::-1, :], grid[:, ::-1]]

    def handed(g: np.ndarray) -> bool:
        a, b = g[0, 1] - g[0, 0], g[1, 0] - g[0, 0]
        return float(a[0] * b[1] - a[1] * b[0]) > 0

    def cell(g: np.ndarray, r: int, c: int) -> np.ndarray:
        return g[r: r + 2, c: c + 2].reshape(-1, 2).mean(axis=0)

    ok = [g for g in cands if handed(g)]
    if not ok:
        return None
    if board.orientation_ambiguous:
        return min(ok, key=lambda g: float(g[0, 0].sum()))
    spacing = float(np.median(np.linalg.norm(np.diff(grid, axis=1), axis=2)))
    rad = max(1, int(spacing * 0.15))
    for g in ok:
        first = _patch_mean(gray, cell(g, 0, 0), rad)
        nxt = _patch_mean(gray, cell(g, 0, 1) if cols > 2 else cell(g, 1, 0), rad)
        if first < nxt:
            return g
    return None


def detect_chessboard(gray: np.ndarray, board: BoardSpec, downscale: float = 1.0, frame: int = 0) -> Optional[Detection]:
    """Plain checkerboard: cv2.findChessboardCorners (whole grid), cv2.cornerSubPix at full resolution."""
    cols, rows = board.inner_corners
    small = gray
    if downscale < 1.0:
        small = cv2.resize(gray, None, fx=downscale, fy=downscale, interpolation=cv2.INTER_AREA)
    flags = cv2.CALIB_CB_ADAPTIVE_THRESH | cv2.CALIB_CB_NORMALIZE_IMAGE | cv2.CALIB_CB_FAST_CHECK
    found, corners = cv2.findChessboardCorners(small, (cols, rows), flags=flags)
    if not found or corners is None or len(corners) != cols * rows:
        return None
    corners = corners.astype(np.float32).reshape(-1, 1, 2)
    if downscale < 1.0:
        corners = corners / np.float32(downscale)
    g = corners.reshape(rows, cols, 2)
    spacing = min(float(np.median(np.linalg.norm(np.diff(g, axis=1), axis=2))),
                  float(np.median(np.linalg.norm(np.diff(g, axis=0), axis=2))))
    # The search window must stay inside one square or it snaps to a neighbouring corner.
    win = int(np.clip(spacing * 0.35, 2, 25))
    crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 50, 1e-4)
    cv2.cornerSubPix(gray, corners, (win, win), (-1, -1), crit)
    ordered = _board_order(gray, corners.reshape(rows, cols, 2).astype(np.float64), board)
    if ordered is None:
        return None
    return Detection(frame, np.arange(cols * rows), ordered.reshape(-1, 2))


def _detect_file(args: Tuple[str, Dict[str, Any], int, float, int]) -> Tuple[int, Optional[Detection], Tuple[int, int]]:
    path, board_d, min_corners, downscale, frame = args
    img = cv2.imread(path, cv2.IMREAD_UNCHANGED)
    if img is None:
        return frame, None, (0, 0)
    h, w = img.shape[:2]
    board = BoardSpec.from_dict(board_d)
    return frame, detect(img, board, min_corners, downscale, frame), (w, h)


def detect_files(
    camera_id: str,
    frames: Sequence[Tuple[int, str]],
    board: BoardSpec,
    min_corners: int = 12,
    downscale: float = 0.5,
    workers: Optional[int] = None,
    progress: Optional[Any] = None,
) -> CameraDetections:
    """Detect over many frame files with one process per core (spec 8.2, NFR-05)."""
    jobs = [(p, board.to_dict(), min_corners, downscale, f) for f, p in frames]
    out: List[Detection] = []
    size = (0, 0)
    workers = workers or max(1, (os.cpu_count() or 2) - 1)
    if workers == 1 or len(jobs) < 4:
        results: Iterable[Tuple[int, Optional[Detection], Tuple[int, int]]] = map(_detect_file, jobs)
        for i, (f, d, s) in enumerate(results):
            size = s if s != (0, 0) else size
            if d is not None:
                out.append(d)
            if progress:
                progress((i + 1) / len(jobs))
    else:
        with ProcessPoolExecutor(max_workers=workers) as ex:
            for i, (f, d, s) in enumerate(ex.map(_detect_file, jobs, chunksize=2)):
                size = s if s != (0, 0) else size
                if d is not None:
                    out.append(d)
                if progress:
                    progress((i + 1) / len(jobs))
    out.sort(key=lambda d: d.frame)
    return CameraDetections(camera_id, size, out)
