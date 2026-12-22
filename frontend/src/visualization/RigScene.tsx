// Scene parts shared by the 3D rig view and the Spatial page: camera frusta,
// the capture volume and the world axes, all in world coordinates (Z up, metres).
import { useMemo } from "react";
import { Html, Line } from "@react-three/drei";
import { Object3D, Vector3 } from "three";
import type { ProfileCamera } from "../api/types";
import { frustumCorners, toWorld } from "./frames";

Object3D.DEFAULT_UP.set(0, 0, 1); // world is Z up; set before any camera/controls are created

const DEPTH = 0.35; // frustum length drawn, metres

export type FrustumCam = Pick<ProfileCamera, "camera_id" | "K" | "R" | "t" | "resolution">;

export function Frustum({ cam, color, ghost, label, selected, onSelect }: {
  cam: FrustumCam; color: string; ghost?: boolean; label?: boolean; selected?: boolean; onSelect?: () => void;
}) {
  const geo = useMemo(() => {
    if (!cam.R || !cam.t) return null;
    const [w, h] = cam.resolution || [2 * cam.K[0][2], 2 * cam.K[1][2]];
    const corners = frustumCorners(cam.K, w, h, DEPTH).map((v) => new Vector3(...toWorld(cam.R!, cam.t!, [v.x, v.y, v.z])));
    const c = new Vector3(...toWorld(cam.R, cam.t, [0, 0, 0]));
    // "up" tick on the top edge so image orientation is visible
    const topMid = corners[0].clone().add(corners[1]).multiplyScalar(0.5);
    const up = new Vector3(...toWorld(cam.R, cam.t, [0, -((h / 2) / cam.K[1][1]) * DEPTH * 1.25, DEPTH]));
    return { c, corners, topMid, up };
  }, [cam]);
  if (!geo) return null;
  const { c, corners, topMid, up } = geo;
  const segs: Vector3[][] = [...corners.map((k) => [c, k]), [...corners, corners[0]], [corners[0], up, corners[1]]];
  return (
    <group onClick={(e) => { e.stopPropagation(); onSelect?.(); }}>
      {segs.map((pts, i) => (
        <Line key={i} points={pts} color={color} lineWidth={selected ? 3 : ghost ? 1 : 1.75} transparent opacity={ghost ? 0.35 : 1} dashed={ghost} dashSize={0.03} gapSize={0.02} />
      ))}
      {!ghost && (
        <mesh position={c}>
          <sphereGeometry args={[0.03, 12, 12]} />
          <meshBasicMaterial color={color} />
        </mesh>
      )}
      {label && !ghost && (
        <Html position={topMid} center distanceFactor={8} style={{ pointerEvents: "none" }}>
          <div className="whitespace-nowrap rounded bg-black/70 px-1 text-[11px] text-white">{cam.camera_id}</div>
        </Html>
      )}
    </group>
  );
}

export function Volume({ size }: { size: [number, number, number] }) {
  const [x, y, z] = size.map((v) => v / 1000);
  const b = [[-x / 2, -y / 2], [x / 2, -y / 2], [x / 2, y / 2], [-x / 2, y / 2], [-x / 2, -y / 2]];
  return (
    <group>
      <Line points={b.map(([a, c]) => [a, c, 0] as [number, number, number])} color="#474747" lineWidth={1} />
      <Line points={b.map(([a, c]) => [a, c, z] as [number, number, number])} color="#303030" lineWidth={1} dashed dashSize={0.1} gapSize={0.08} />
      {b.slice(0, 4).map(([a, c], i) => <Line key={i} points={[[a, c, 0], [a, c, z]]} color="#303030" lineWidth={1} dashed dashSize={0.1} gapSize={0.08} />)}
    </group>
  );
}

/** The camera's own axes at its centre: x right (red), y down (green), z forward (blue), OpenCV convention. */
export function CameraAxes({ R, t, size = 0.2 }: { R: number[][]; t: number[]; size?: number }) {
  const pts = useMemo(() => {
    const w = (p: number[]) => toWorld(R, t, p) as [number, number, number];
    return { c: w([0, 0, 0]), x: w([size, 0, 0]), y: w([0, size, 0]), z: w([0, 0, size]) };
  }, [R, t, size]);
  return (
    <group>
      <Line points={[pts.c, pts.x]} color="#e5484d" lineWidth={1.5} />
      <Line points={[pts.c, pts.y]} color="#30a46c" lineWidth={1.5} />
      <Line points={[pts.c, pts.z]} color="#4f8ff7" lineWidth={1.5} />
    </group>
  );
}

/** The fixed world-reference checkerboard: outline at its measured pose, and its centre. */
export function ReferenceBoard({ outline, label }: { outline: [number, number, number][]; label?: string }) {
  const centre = outline.reduce((a, p) => [a[0] + p[0] / 4, a[1] + p[1] / 4, a[2] + p[2] / 4], [0, 0, 0]) as [number, number, number];
  return (
    <group>
      <Line points={[...outline, outline[0]]} color="#f5d90a" lineWidth={2} />
      <Line points={[outline[0], outline[2]]} color="#f5d90a" lineWidth={0.75} transparent opacity={0.5} />
      <Line points={[outline[1], outline[3]]} color="#f5d90a" lineWidth={0.75} transparent opacity={0.5} />
      {label && (
        <Html position={centre} center distanceFactor={8} style={{ pointerEvents: "none" }}>
          <div className="whitespace-nowrap rounded bg-black/70 px-1 text-[11px] text-[#f5d90a]">{label}</div>
        </Html>
      )}
    </group>
  );
}

export function Axes() {
  return (
    <group>
      <Line points={[[0, 0, 0], [0.5, 0, 0]]} color="#e5484d" lineWidth={2} />
      <Line points={[[0, 0, 0], [0, 0.5, 0]]} color="#30a46c" lineWidth={2} />
      <Line points={[[0, 0, 0], [0, 0, 0.5]]} color="#4f8ff7" lineWidth={2} />
      <Html position={[0.58, 0, 0]} center style={{ pointerEvents: "none" }}><span className="text-[11px] text-ink">X</span></Html>
      <Html position={[0, 0.58, 0]} center style={{ pointerEvents: "none" }}><span className="text-[11px] text-ink">Y</span></Html>
      <Html position={[0, 0, 0.58]} center style={{ pointerEvents: "none" }}><span className="text-[11px] text-ink">Z</span></Html>
    </group>
  );
}
