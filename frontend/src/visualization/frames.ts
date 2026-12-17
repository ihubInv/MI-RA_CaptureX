// The ONLY place where OpenCV camera conventions meet Three.js (spec 12).
//
// VRCS world: right-handed, Z up, metres. Profiles store T_cam_world = [R | t]
// (x_cam = R x_world + t), OpenCV camera axes: +X right, +Y down, +Z forward.
//
// The scene keeps world coordinates unchanged (Z up: Object3D.DEFAULT_UP is set
// to +Z in RigView). Camera geometry (frusta) is built in OpenCV camera
// coordinates and placed with T_world_cam = [Rᵀ | C], C = -Rᵀ t. Nothing else
// flips axes.
import { Matrix4, Vector3 } from "three";

export type Mat3 = number[][];
export type Vec3 = number[];

export function cameraCenter(R: Mat3, t: Vec3): Vec3 {
  // C = -Rᵀ t
  return [0, 1, 2].map((j) => -(R[0][j] * t[0] + R[1][j] * t[1] + R[2][j] * t[2]));
}

/** T_world_cam as a Three.js Matrix4: maps OpenCV camera coordinates to world. */
export function worldFromCamera(R: Mat3, t: Vec3): Matrix4 {
  const C = cameraCenter(R, t);
  const m = new Matrix4();
  // Matrix4.set takes row-major arguments. Rows of Rᵀ are columns of R.
  m.set(
    R[0][0], R[1][0], R[2][0], C[0],
    R[0][1], R[1][1], R[2][1], C[1],
    R[0][2], R[1][2], R[2][2], C[2],
    0, 0, 0, 1,
  );
  return m;
}

/** Viewing direction (camera +Z) in world coordinates: the third row of R. */
export function viewDirection(R: Mat3): Vec3 {
  return [R[2][0], R[2][1], R[2][2]];
}

/**
 * Frustum corners in OpenCV camera coordinates at depth `depth` metres,
 * from the intrinsics K and image size (top-left, top-right, bottom-right, bottom-left).
 */
export function frustumCorners(K: Mat3, width: number, height: number, depth: number): Vector3[] {
  const fx = K[0][0], fy = K[1][1], cx = K[0][2], cy = K[1][2];
  const px: [number, number][] = [[0, 0], [width, 0], [width, height], [0, height]];
  return px.map(([u, v]) => new Vector3(((u - cx) / fx) * depth, ((v - cy) / fy) * depth, depth));
}

/** Apply T_world_cam to a point given in camera coordinates. */
export function toWorld(R: Mat3, t: Vec3, p: Vec3): Vec3 {
  const v = new Vector3(p[0], p[1], p[2]).applyMatrix4(worldFromCamera(R, t));
  return [v.x, v.y, v.z];
}
