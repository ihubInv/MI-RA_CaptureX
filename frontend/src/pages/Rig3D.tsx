// 3D rig view (spec 12): camera frusta in the world frame (Z up, metres), coloured by
// the last movement check, with an optional second profile drawn as ghosts for comparison.
import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Canvas } from "@react-three/fiber";
import { Html, Line, OrbitControls } from "@react-three/drei";
import { Object3D, Vector3 } from "three";
import { api } from "../api/client";
import type { Overview, Profile, ProfileCamera, ProfileSummary } from "../api/types";
import { frustumCorners, toWorld, viewDirection } from "../visualization/frames";
import { ver, Card, Empty, ErrorBox, fmt, MOVE_META, MoveChip, PageTitle, Select } from "../components/ui";

Object3D.DEFAULT_UP.set(0, 0, 1); // world is Z up; set before any camera/controls are created

const DEPTH = 0.35; // frustum length drawn, metres

function Frustum({ cam, color, ghost, label, selected, onSelect }: {
  cam: ProfileCamera; color: string; ghost?: boolean; label?: boolean; selected?: boolean; onSelect?: () => void;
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

function Volume({ size }: { size: [number, number, number] }) {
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

function Axes() {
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

export default function Rig3DPage() {
  const profiles = useQuery({ queryKey: ["profiles", "rig"], queryFn: () => api<ProfileSummary[]>("/api/profiles?kind=rig") });
  const ov = useQuery({ queryKey: ["overview"], queryFn: () => api<Overview>("/api/overview") });
  const cfg = useQuery({ queryKey: ["settings"], queryFn: () => api<any>("/api/settings") });
  const rigs = profiles.data || [];
  const activeId = rigs.find((p) => p.status === "approved")?.id ?? rigs[0]?.id;
  const [pid, setPid] = useState<number | "">("");
  const [cmpId, setCmpId] = useState<number | "">("");
  const [labels, setLabels] = useState(true);
  const [sel, setSel] = useState<string | null>(null);
  const shownId = pid || activeId;
  const prof = useQuery({ queryKey: ["profile", shownId], queryFn: () => api<Profile>(`/api/profiles/${shownId}`), enabled: !!shownId });
  const cmp = useQuery({ queryKey: ["profile", cmpId], queryFn: () => api<Profile>(`/api/profiles/${cmpId}`), enabled: !!cmpId });
  const moves = Object.fromEntries((ov.data?.cameras || []).map((c) => [c.id, c.movement?.status]));
  const cams = prof.data?.document.cameras || [];
  const selCam = cams.find((c) => c.camera_id === sel);
  const cmpCam = cmp.data?.document.cameras.find((c) => c.camera_id === sel);
  const shift = selCam?.center_m && cmpCam?.center_m ? Math.hypot(...selCam.center_m.map((v, i) => (v - cmpCam.center_m![i]) * 1000)) : null;
  const volume = (cfg.data?.world?.volume_mm || [4000, 4000, 2500]) as [number, number, number];
  const opts = rigs.map((p) => ({ value: p.id, label: `${ver(p.rig_version)} · ${p.status}` }));
  return (
    <div>
      <PageTitle
        title="3D rig view"
        sub="World frame: Z up, metres, origin at the world reference board. Drag to orbit, scroll to zoom, click a camera."
        actions={<>
          <Select value={shownId || ""} onChange={(v) => setPid(v)} options={opts} />
          <Select value={cmpId} onChange={(v) => setCmpId(v)} placeholder="Compare with…" options={opts.filter((o) => o.value !== shownId)} />
          {cmpId && <button className="text-sm text-accent" onClick={() => setCmpId("")}>clear</button>}
          <label className="flex items-center gap-1 text-sm"><input type="checkbox" checked={labels} onChange={(e) => setLabels(e.target.checked)} /> labels</label>
        </>}
      />
      <ErrorBox error={prof.error || profiles.error} />
      {!shownId ? <Empty>No rig profile yet. Run an extrinsic calibration first.</Empty> : (
        <div className="grid gap-4 xl:grid-cols-[1fr_300px]">
          <div className="h-[72vh] overflow-hidden rounded-lg border border-line bg-[#141414]">
            <Canvas camera={{ position: [5.5, -6.5, 4.5], fov: 45, near: 0.05, far: 100 }} onPointerMissed={() => setSel(null)}>
              <ambientLight intensity={0.8} />
              <gridHelper args={[8, 16, "#303030", "#222222"]} rotation={[Math.PI / 2, 0, 0]} />
              <Volume size={volume} />
              <Axes />
              {cams.map((c) => (
                <Frustum key={c.camera_id} cam={c} color={MOVE_META[moves[c.camera_id] || "not_verified"].hex} label={labels}
                         selected={sel === c.camera_id} onSelect={() => setSel(c.camera_id)} />
              ))}
              {(cmp.data?.document.cameras || []).map((c) => <Frustum key={`g-${c.camera_id}`} cam={c} color="#a3a3a3" ghost />)}
              <OrbitControls makeDefault target={[0, 0, 1]} />
            </Canvas>
          </div>
          <div className="space-y-4">
            <Card title="Colour = last movement check">
              <ul className="space-y-1 text-sm">
                {(["stable", "watch", "moved", "optics_changed", "not_verified"] as const).map((s) => (
                  <li key={s} className="flex items-center gap-2">
                    <span className="h-0.5 w-6" style={{ background: MOVE_META[s].hex }} aria-hidden />
                    <MoveChip status={s} small />
                  </li>
                ))}
                {cmpId && <li className="flex items-center gap-2 text-ink-muted"><span className="h-0.5 w-6 border-t border-dashed border-ink-muted" aria-hidden />comparison profile</li>}
              </ul>
            </Card>
            <Card title={selCam ? selCam.camera_id : "Camera"}>
              {!selCam ? <div className="text-sm text-ink-muted">Click a camera.</div> : (
                <dl className="grid grid-cols-2 gap-y-1 text-sm">
                  <dt className="text-ink-faint">Status</dt><dd><MoveChip status={moves[selCam.camera_id]} small /></dd>
                  <dt className="text-ink-faint">Centre (m)</dt><dd className="font-mono text-xs">{selCam.center_m?.map((v) => v.toFixed(3)).join(", ")}</dd>
                  <dt className="text-ink-faint">Height</dt><dd>{fmt(selCam.center_m?.[2], 3, " m")}</dd>
                  <dt className="text-ink-faint">Looking</dt><dd className="font-mono text-xs">{selCam.R ? viewDirection(selCam.R).map((v) => v.toFixed(2)).join(", ") : "—"}</dd>
                  <dt className="text-ink-faint">RMS</dt><dd>{fmt(selCam.rms_px, 3, " px")}</dd>
                  <dt className="text-ink-faint">fx</dt><dd>{fmt(selCam.K[0][0], 1)}</dd>
                  {shift !== null && <><dt className="text-ink-faint">Shift vs {ver(cmp.data?.rig_version)}</dt><dd>{fmt(shift, 2, " mm")}</dd></>}
                </dl>
              )}
            </Card>
          </div>
        </div>
      )}
    </div>
  );
}
