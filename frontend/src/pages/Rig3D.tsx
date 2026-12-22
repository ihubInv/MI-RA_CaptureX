// 3D rig view (spec 12): camera frusta in the world frame (Z up, metres), coloured by
// the last movement check, with an optional second profile drawn as ghosts for comparison.
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Canvas } from "@react-three/fiber";
import { OrbitControls } from "@react-three/drei";
import { api } from "../api/client";
import type { Overview, Profile, ProfileSummary } from "../api/types";
import { viewDirection } from "../visualization/frames";
import { Axes, Frustum, Volume } from "../visualization/RigScene";
import { ver, Card, Empty, ErrorBox, fmt, MOVE_META, MoveChip, PageTitle, Select } from "../components/ui";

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
