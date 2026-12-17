"""Export a profile for downstream tools (FR-29): JSON, OpenCV YAML, COLMAP text.

Each exporter takes the rig.json document (spec 10.3) and returns
{filename: text}; the API zips multi-file exports.
"""

from __future__ import annotations

import io
import json
import zipfile
from typing import Any, Dict, List, Mapping

import cv2
import numpy as np

from ..calibration.camera_model import DIST_NAMES


def _dist_array(dist: Mapping[str, Any]) -> np.ndarray:
    n = 8 if dist.get("model") == "rational8" else 5
    return np.array([float(dist.get(k, 0.0) or 0.0) for k in DIST_NAMES[:n]])


def to_json(doc: Mapping[str, Any]) -> Dict[str, str]:
    return {f"vrcs_rig_v{doc['rig_version']}.json": json.dumps(doc, indent=2)}


def to_opencv_yaml(doc: Mapping[str, Any]) -> Dict[str, str]:
    """One OpenCV FileStorage YAML per camera (camera_matrix, distortion_coefficients, R, t)."""
    out: Dict[str, str] = {}
    for c in doc["cameras"]:
        fs = cv2.FileStorage(f"{c['camera_id']}.yml", cv2.FILE_STORAGE_WRITE | cv2.FILE_STORAGE_MEMORY)
        res = c.get("resolution") or [0, 0]
        fs.write("camera_id", c["camera_id"])
        fs.write("image_width", int(res[0]))
        fs.write("image_height", int(res[1]))
        fs.write("camera_matrix", np.asarray(c["K"], dtype=np.float64))
        fs.write("distortion_coefficients", _dist_array(c["dist"]).reshape(1, -1))
        fs.write("R", np.asarray(c["R"], dtype=np.float64))
        fs.write("t", np.asarray(c["t"], dtype=np.float64).reshape(3, 1))
        fs.write("rig_version", str(doc["rig_version"]))
        fs.write("convention", "T_cam_world: x_cam = R * X_world + t; metres; world Z up")
        out[f"{c['camera_id']}.yml"] = fs.releaseAndGetString()
    return out


def _quat_wxyz(R: np.ndarray) -> List[float]:
    """Rotation matrix -> unit quaternion (w, x, y, z), w >= 0."""
    m = np.asarray(R, dtype=float)
    tr = np.trace(m)
    if tr > 0:
        s = 2.0 * np.sqrt(tr + 1.0)
        q = [0.25 * s, (m[2, 1] - m[1, 2]) / s, (m[0, 2] - m[2, 0]) / s, (m[1, 0] - m[0, 1]) / s]
    else:
        i = int(np.argmax(np.diag(m)))
        j, k = (i + 1) % 3, (i + 2) % 3
        s = 2.0 * np.sqrt(1.0 + m[i, i] - m[j, j] - m[k, k])
        q = [0.0, 0.0, 0.0, 0.0]
        q[0] = (m[k, j] - m[j, k]) / s
        q[1 + i] = 0.25 * s
        q[1 + j] = (m[j, i] + m[i, j]) / s
        q[1 + k] = (m[k, i] + m[i, k]) / s
    qa = np.array(q)
    qa /= np.linalg.norm(qa)
    if qa[0] < 0:
        qa = -qa
    return qa.tolist()


def to_colmap(doc: Mapping[str, Any]) -> Dict[str, str]:
    """COLMAP cameras.txt / images.txt / empty points3D.txt.

    Model FULL_OPENCV keeps k3 (plain OPENCV would drop it). COLMAP puts the
    pixel origin at the corner of the top-left pixel, OpenCV at its centre,
    so cx and cy shift by +0.5. Poses are world-to-camera, as VRCS stores them.
    """
    cams = ["# Camera list with one line of data per camera:", "#   CAMERA_ID, MODEL, WIDTH, HEIGHT, PARAMS[]"]
    imgs = ["# Image list with two lines of data per image:", "#   IMAGE_ID, QW, QX, QY, QZ, TX, TY, TZ, CAMERA_ID, NAME", "#   POINTS2D[] as (X, Y, POINT3D_ID)"]
    for i, c in enumerate(doc["cameras"], start=1):
        K = np.asarray(c["K"], dtype=float)
        d = np.zeros(8)
        da = _dist_array(c["dist"])
        d[: da.size] = da
        w, h = c.get("resolution") or [0, 0]
        params = [K[0, 0], K[1, 1], K[0, 2] + 0.5, K[1, 2] + 0.5, *d.tolist()]
        cams.append(f"{i} FULL_OPENCV {int(w)} {int(h)} " + " ".join(f"{p:.10g}" for p in params))
        q = _quat_wxyz(np.asarray(c["R"]))
        t = np.asarray(c["t"], dtype=float).ravel()
        imgs.append(f"{i} " + " ".join(f"{v:.12g}" for v in (*q, *t)) + f" {i} {c['camera_id']}.png")
        imgs.append("")
    return {
        "cameras.txt": "\n".join(cams) + "\n",
        "images.txt": "\n".join(imgs) + "\n",
        "points3D.txt": "# 3D point list (empty: VRCS exports cameras only)\n",
    }


EXPORTERS = {"json": to_json, "opencv": to_opencv_yaml, "colmap": to_colmap}


def export(doc: Mapping[str, Any], fmt: str) -> Dict[str, str]:
    if fmt not in EXPORTERS:
        raise ValueError(f"unknown export format {fmt!r}; use one of {', '.join(EXPORTERS)}")
    return EXPORTERS[fmt](doc)


def zip_files(files: Mapping[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()
