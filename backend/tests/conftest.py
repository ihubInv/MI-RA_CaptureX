from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
sys.path.insert(0, str(BACKEND))
os.environ.setdefault("VRCS_CONFIG_DIR", str(REPO / "config"))
os.environ["VRCS_ENV_FILE"] = ""  # tests never read vrcs/.env (it points at a real database)

from vrcs.calibration import synthetic as S  # noqa: E402
from vrcs.calibration.extrinsic import calibrate_extrinsics  # noqa: E402


@pytest.fixture(scope="session")
def rig() -> S.SyntheticRig:
    return S.make_ring_rig(seed=0)


@pytest.fixture(scope="session")
def rig_detections(rig):
    return S.observe(rig, S.random_board_path(80, seed=1), seed=2)


@pytest.fixture(scope="session")
def world_ref_detections(rig):
    frames = {i: S.world_ref_pose() for i in range(3)}
    return S.observe(rig, frames, seed=5)


@pytest.fixture(scope="session")
def calibrated(rig, rig_detections, world_ref_detections):
    """A full 16-camera calibration of the synthetic rig (shared by several tests)."""
    return calibrate_extrinsics(rig_detections, rig.intrinsics, rig.board, world_ref_detections=world_ref_detections)
