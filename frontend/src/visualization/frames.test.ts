import { describe, expect, it } from "vitest";
import { cameraCenter, frustumCorners, toWorld, viewDirection, worldFromCamera } from "./frames";

// A camera 3 m out on -Y, at 1.5 m height, looking along +Y (horizontal), image "up" = world +Z.
// OpenCV axes in world: x_cam = +X, y_cam (down) = -Z, z_cam (forward) = +Y.
const R = [
  [1, 0, 0],
  [0, 0, -1],
  [0, 1, 0],
];
const C = [0, -3, 1.5];
const t = R.map((row) => -(row[0] * C[0] + row[1] * C[1] + row[2] * C[2]));

describe("frames", () => {
  it("recovers the camera centre", () => {
    cameraCenter(R, t).forEach((v, i) => expect(v).toBeCloseTo(C[i], 12));
  });
  it("maps the camera origin to the centre and +Z to the view direction", () => {
    toWorld(R, t, [0, 0, 0]).forEach((v, i) => expect(v).toBeCloseTo(C[i], 12));
    const f = toWorld(R, t, [0, 0, 1]);
    expect(f[1] - C[1]).toBeCloseTo(1, 12);
    expect(viewDirection(R)).toEqual([0, 1, 0]);
  });
  it("puts image-up (−y_cam) at world +Z", () => {
    const up = toWorld(R, t, [0, -1, 0]);
    expect(up[2] - C[2]).toBeCloseTo(1, 12);
  });
  it("is the inverse of x_cam = R x_world + t", () => {
    const pw = [0.4, 0.7, 0.9];
    const pc = R.map((row, i) => row[0] * pw[0] + row[1] * pw[1] + row[2] * pw[2] + t[i]);
    toWorld(R, t, pc).forEach((v, i) => expect(v).toBeCloseTo(pw[i], 12));
    expect(worldFromCamera(R, t).determinant()).toBeCloseTo(1, 12);
  });
  it("builds frustum corners through the image corners", () => {
    const K = [[1000, 0, 500], [0, 1000, 400], [0, 0, 1]];
    const [tl, , br] = frustumCorners(K, 1000, 800, 2);
    expect(tl.x).toBeCloseTo(-1);
    expect(tl.y).toBeCloseTo(-0.8);
    expect(br.x).toBeCloseTo(1);
    expect(br.z).toBeCloseTo(2);
  });
});
