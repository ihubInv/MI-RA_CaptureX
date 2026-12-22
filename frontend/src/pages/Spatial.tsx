// Spatial sync: every camera in one world frame, all camera-pair transforms, baseline vs
// the poses a movement check measured, and a draft profile with moved cameras re-posed.
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Canvas } from "@react-three/fiber";
import { Line, OrbitControls } from "@react-three/drei";
import { api, can, post } from "../api/client";
import type { CameraPair, Job, MoveStatus, ProfileSummary, SpatialCompare, SpatialPlan, SpatialPose, SpatialRig, SpatialRigCamera, SpatialWatch, Verification } from "../api/types";
import { Axes, CameraAxes, Frustum, ReferenceBoard, Volume, type FrustumCam } from "../visualization/RigScene";
import { Button, Card, Empty, ErrorBox, fmt, JobPanel, MOVE_META, MoveChip, PageTitle, Select, Stat, td, th, ver, when } from "../components/ui";
import SpatialWorkflow from "./SpatialWorkflow";

function frustumCam(p: SpatialPose, K: number[][], resolution: [number, number] | null): FrustumCam {
  const T = p.T_cam_world;
  return { camera_id: p.camera_id, K, resolution, R: T.slice(0, 3).map((r) => r.slice(0, 3)), t: T.slice(0, 3).map((r) => r[3]) };
}

const xyz = (v: number[] | null | undefined, d = 1) => (v ? v.map((x) => fmt(x, d)).join(", ") : "—");

function Scene({ rig, cmp, show, sel, onSelect, labels, axes }: {
  rig: SpatialRig; cmp: SpatialCompare | undefined; show: "baseline" | "current" | "both"; sel: string | null; onSelect: (c: string | null) => void; labels: boolean; axes: boolean;
}) {
  const byId = Object.fromEntries(rig.cameras.map((c) => [c.camera_id, c]));
  const status = (c: string): MoveStatus => (cmp?.cameras.find((x) => x.camera_id === c)?.status || rig.latest_movement[c]?.status || "not_verified") as MoveStatus;
  const moved = (cmp?.cameras || []).filter((c) => c.current && (c.status === "moved" || c.status === "watch"));
  return (
    <Canvas camera={{ position: [5.5, -6.5, 4.5], fov: 45, near: 0.05, far: 100 }} onPointerMissed={() => onSelect(null)}>
      <ambientLight intensity={0.8} />
      <gridHelper args={[8, 16, "#303030", "#222222"]} rotation={[Math.PI / 2, 0, 0]} />
      <Volume size={rig.volume_mm} />
      <Axes />
      {rig.world_reference && <ReferenceBoard outline={rig.world_reference.outline_world_m} label={labels ? `${rig.world_reference.board_id} (world reference)` : undefined} />}
      {axes && rig.cameras.map((c) => {
        const f = frustumCam(c, c.K, c.resolution);
        return <CameraAxes key={`ax-${c.camera_id}`} R={f.R!} t={f.t!} />;
      })}
      {show !== "current" && rig.cameras.map((c) => {
        const ghost = show === "both" && moved.some((m) => m.camera_id === c.camera_id);
        return (
          <Frustum key={c.camera_id} cam={frustumCam(c, c.K, c.resolution)} color={ghost ? "#a3a3a3" : MOVE_META[status(c.camera_id)].hex}
                   ghost={ghost} label={labels} selected={sel === c.camera_id} onSelect={() => onSelect(c.camera_id)} />
        );
      })}
      {show !== "baseline" && moved.map((m) => {
        const base = byId[m.camera_id];
        if (!base || !m.current) return null;
        const a = base.position_mm.map((v) => v / 1000) as [number, number, number];
        const b = m.current.position_mm.map((v) => v / 1000) as [number, number, number];
        const hex = MOVE_META[m.status].hex;
        return (
          <group key={`now-${m.camera_id}`}>
            <Frustum cam={frustumCam(m.current, base.K, base.resolution)} color={hex} label={labels}
                     selected={sel === m.camera_id} onSelect={() => onSelect(m.camera_id)} />
            <Line points={[a, b]} color={hex} lineWidth={2.5} />
          </group>
        );
      })}
      {show === "current" && rig.cameras.filter((c) => !moved.some((m) => m.camera_id === c.camera_id)).map((c) => (
        <Frustum key={c.camera_id} cam={frustumCam(c, c.K, c.resolution)} color={MOVE_META[status(c.camera_id)].hex}
                 label={labels} selected={sel === c.camera_id} onSelect={() => onSelect(c.camera_id)} />
      ))}
      <OrbitControls makeDefault target={[0, 0, 1]} />
    </Canvas>
  );
}

function PoseRows({ p, label }: { p: SpatialPose; label: string }) {
  return (
    <>
      <dt className="col-span-2 mt-2 text-[11px] font-medium uppercase tracking-wider text-ink-faint">{label}</dt>
      <dt className="text-ink-faint">X, Y, Z (mm)</dt><dd className="font-mono text-xs">{xyz(p.position_mm)}</dd>
      <dt className="text-ink-faint">Heading / pitch / roll</dt><dd className="font-mono text-xs">{fmt(p.heading_deg, 2)}° / {fmt(p.pitch_deg, 2)}° / {fmt(p.roll_deg, 2)}°</dd>
      <dt className="text-ink-faint">Looking</dt><dd className="font-mono text-xs">{xyz(p.viewing_direction, 3)}</dd>
      <dt className="text-ink-faint">Quaternion (w,x,y,z)</dt><dd className="font-mono text-xs">{xyz(p.quaternion_wxyz, 4)}</dd>
    </>
  );
}

function Matrix({ m, raw }: { m: number[][]; raw?: boolean }) {
  return (
    <table className="font-mono text-xs tabular-nums">
      <tbody>
        {m.map((r, i) => (
          <tr key={i}>{r.map((v, j) => <td key={j} className="px-2 py-0.5 text-right">{!raw && j === 3 && i < 3 ? fmt(v * 1000, 1) : fmt(v, 5)}</td>)}</tr>
        ))}
      </tbody>
    </table>
  );
}

function PairMatrix({ cams, pairs, changed, onPick, picked }: {
  cams: string[]; pairs: CameraPair[]; changed: Set<string>; onPick: (k: string) => void; picked: string | null;
}) {
  const by = Object.fromEntries(pairs.map((p) => [`${p.a}|${p.b}`, p]));
  const max = Math.max(1, ...pairs.map((p) => p.baseline_mm));
  return (
    <div className="overflow-x-auto">
      <table className="text-[11px] tabular-nums">
        <thead>
          <tr><th />{cams.map((c) => <th key={c} className="px-1 py-1 font-medium text-ink-faint">{c.replace("CAM_", "")}</th>)}</tr>
        </thead>
        <tbody>
          {cams.map((a) => (
            <tr key={a}>
              <th className="pr-2 text-right font-medium text-ink-faint">{a.replace("CAM_", "")}</th>
              {cams.map((b) => {
                if (a === b) return <td key={b} className="h-7 w-12 bg-surface-3" />;
                const key = a < b ? `${a}|${b}` : `${b}|${a}`;
                const p = by[key];
                if (!p) return <td key={b} />;
                const hot = changed.has(key);
                const shade = 0.12 + 0.5 * (p.baseline_mm / max);
                return (
                  <td key={b} onClick={() => onPick(key)} title={`${p.a} ↔ ${p.b}: ${fmt(p.baseline_mm, 0)} mm, ${fmt(p.rotation_deg, 1)}°`}
                      className={`h-7 w-12 cursor-pointer border text-center ${picked === key ? "border-accent" : hot ? "border-critical" : "border-surface-1"} ${hot ? "text-critical" : "text-ink"}`}
                      style={{ background: hot ? "rgba(220,60,61,0.25)" : `rgba(79,143,247,${shade.toFixed(2)})` }}>
                    {fmt(p.baseline_mm / 1000, 2)}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
      <p className="mt-2 text-xs text-ink-faint">Cell = distance between the two camera centres (m). Red = relation changed in the selected check. Click a cell for T_a_b.</p>
    </div>
  );
}

function UpdatePanel({ cmp, onDone }: { cmp: SpatialCompare; onDone: () => void }) {
  const [watch, setWatch] = useState(false);
  const [job, setJob] = useState<string | null>(null);
  const vid = cmp.verification.id;
  const plan = useQuery({
    queryKey: ["spatial-plan", vid, watch],
    queryFn: () => post<SpatialPlan>("/api/spatial/plan", { verification_id: vid, include_watch: watch }),
    enabled: cmp.has_poses,
  });
  const run = useMutation({ mutationFn: () => post<Job>("/api/spatial/update", { verification_id: vid, include_watch: watch }), onSuccess: (j) => setJob(j.job_id) });
  const p = plan.data;
  if (!cmp.has_poses) return <div className="text-sm text-ink-muted">This check has no stored poses (made before spatial sync was installed). Run a new check.</div>;
  return (
    <div className="space-y-3 text-sm">
      {!cmp.baseline_is_active && <div className="rounded border border-warning/50 bg-warning/10 px-3 py-2">◐ This check was made against {ver(cmp.baseline_version)}, which is no longer the baseline. Run a new check to update.</div>}
      <label className="flex items-center gap-2"><input type="checkbox" checked={watch} onChange={(e) => setWatch(e.target.checked)} /> also re-pose cameras in <MoveChip status="watch" small /></label>
      <ErrorBox error={plan.error} />
      {p && (
        <>
          {p.blocked.map((b) => <div key={b} className="text-critical">✕ {b}</div>)}
          {Object.entries(p.updated).map(([c, u]) => (
            <div key={c} className="text-good">✓ {c}: new pose, {fmt(u.d_trans_mm, 1)} mm / {fmt(u.d_rot_deg, 2)}° from baseline, fits targets at {fmt(u.reproj_px, 2)} px ({u.n_targets} targets)</div>
          ))}
          {Object.entries(p.skipped).map(([c, why]) => <div key={c} className="text-warning">◐ {c} keeps its baseline pose: {why}</div>)}
          <div className="text-xs text-ink-muted">
            Unchanged: {p.unchanged.filter((c) => !(c in p.skipped)).join(", ") || "—"}. World frame held by {p.anchors.length} Stable camera(s) and the fixed targets.
            {p.comparison.pairs.length > 0 && ` ${p.comparison.pairs.length} camera-pair relations change.`}
          </div>
        </>
      )}
      <div className="flex items-center gap-2">
        <Button kind="primary" role="operator" disabled={!p?.ok || !cmp.baseline_is_active || run.isPending} onClick={() => run.mutate()}>Create updated draft</Button>
        <span className="text-xs text-ink-faint">A new draft version; the approved baseline stays in force until an approver approves the draft.</span>
      </div>
      <ErrorBox error={run.error} />
      <JobPanel jobId={job} onDone={onDone} />
      {job && <Link to="/calibration" className="text-accent hover:underline">Review and approve drafts on the Calibration page →</Link>}
    </div>
  );
}

function WatchCard() {
  const qc = useQueryClient();
  const w = useQuery({ queryKey: ["spatial-watch"], queryFn: () => api<SpatialWatch>("/api/spatial/watch"), refetchInterval: 60_000 });
  const [mins, setMins] = useState<number | "">("");
  const set = useMutation({
    mutationFn: (enabled: boolean) => post<SpatialWatch>("/api/spatial/watch", { enabled, interval_min: mins || undefined }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["spatial-watch"] }),
  });
  const d = w.data;
  return (
    <Card title="Periodic spatial check">
      <div className="space-y-2 text-sm">
        <div>{d?.enabled ? <span className="text-good">● On</span> : <span className="text-ink-muted">○ Off</span>} · every {d?.interval_min ?? "—"} min · last {when(d?.last_started)} · next {d?.next && d.enabled ? (d.next.includes("T") ? when(d.next) : d.next) : "—"}</div>
        {d?.last_error && <div className="text-critical">{d.last_error}</div>}
        <p className="text-xs text-ink-faint">Reads a few frames of the fixed reference targets from each camera's live stream and checks every camera against the baseline. When cameras moved it can create an updated draft; it never approves one.</p>
        {can("admin") && (
          <div className="flex items-center gap-2">
            <input type="number" min={1} placeholder="minutes" value={mins} onChange={(e) => setMins(e.target.value ? Number(e.target.value) : "")}
                   className="w-24 rounded-md border border-line-strong bg-surface-0 px-2 py-1 text-sm" />
            <Button role="admin" onClick={() => set.mutate(!d?.enabled)}>{d?.enabled ? "Switch off" : "Switch on"}</Button>
          </div>
        )}
        <ErrorBox error={set.error} />
      </div>
    </Card>
  );
}

export default function SpatialPage() {
  const active = useQuery({ queryKey: ["profiles", "active"], queryFn: () => api<ProfileSummary | null>("/api/profiles/active") });
  const [chosen, setTab] = useState<"workflow" | "rig" | null>(null);
  const [profileId, setProfileId] = useState<number | null>(null);
  // No approved baseline yet: there is nothing to show in 3D, so start with the workflow.
  const tab = chosen ?? (active.isLoading || active.data ? "rig" : "workflow");
  const tabs = [["workflow", "Calibration workflow"], ["rig", "3D Camera Visualization & movement"]] as const;
  return (
    <div className="space-y-4">
      <PageTitle
        title="Spatial Synchronization"
        sub={<>Checkerboard-based extrinsic calibration: every camera in one world frame (right-handed, Z up, metres, origin at the capture volume centre, fixed by the reference board at its measured pose). Cameras: OpenCV axes (x right, y down, z forward). Temporal sync is unchanged and lives on the Cameras page.</>}
      />
      <div className="flex gap-1 border-b border-line">
        {tabs.map(([k, label]) => (
          <button key={k} onClick={() => setTab(k)} className={`-mb-px border-b-2 px-3 py-2 text-sm ${tab === k ? "border-accent text-ink" : "border-transparent text-ink-muted hover:text-ink"}`}>{label}</button>
        ))}
      </div>
      {tab === "workflow"
        ? <SpatialWorkflow onShowRig={(id) => { setProfileId(id); setTab("rig"); }} />
        : <RigView profileId={profileId} setProfileId={setProfileId} onWorkflow={() => setTab("workflow")} />}
    </div>
  );
}

function RigView({ profileId, setProfileId, onWorkflow }: { profileId: number | null; setProfileId: (id: number | null) => void; onWorkflow: () => void }) {
  const qc = useQueryClient();
  const q = profileId ? `?profile_id=${profileId}` : "";
  const rig = useQuery({ queryKey: ["spatial-rig", profileId ?? "active"], queryFn: () => api<SpatialRig>(`/api/spatial/rig${q}`), retry: false });
  const pairs = useQuery({ queryKey: ["spatial-pairs", profileId ?? "active"], queryFn: () => api<CameraPair[]>(`/api/spatial/pairs${q}`), retry: false, enabled: !!rig.data });
  const profiles = useQuery({ queryKey: ["profiles", "rig"], queryFn: () => api<ProfileSummary[]>("/api/profiles?kind=rig") });
  const checks = useQuery({ queryKey: ["verifications"], queryFn: () => api<Verification[]>("/api/verifications?limit=50") });
  const [vid, setVid] = useState<number | "">("");
  const [sel, setSel] = useState<string | null>(null);
  const [pick, setPick] = useState<string | null>(null);
  const [show, setShow] = useState<"baseline" | "current" | "both">("both");
  const [labels, setLabels] = useState(true);
  const [axes, setAxes] = useState(true);
  const [checkJob, setCheckJob] = useState<string | null>(null);
  const r = rig.data;
  const list = checks.data || [];
  const shownVid = vid || list.find((v) => r && v.baseline_profile_id === r.profile.id)?.id;
  const cmp = useQuery({ queryKey: ["spatial-check", shownVid], queryFn: () => api<SpatialCompare>(`/api/spatial/checks/${shownVid}`), enabled: !!shownVid });
  const live = useMutation({ mutationFn: () => post<Job>("/api/spatial/check", {}), onSuccess: (j) => setCheckJob(j.job_id) });
  const changed = useMemo(() => new Set((cmp.data?.pairs || []).filter((p) => p.d_trans_mm > 0.5 || p.d_rot_deg > 0.02).map((p) => `${p.a}|${p.b}`)), [cmp.data]);
  const refresh = () => ["spatial-rig", "spatial-pairs", "verifications", "spatial-check", "profiles", "overview"].forEach((k) => qc.invalidateQueries({ queryKey: [k] }));

  const profileSelect = (
    <Select value={profileId ?? ""} onChange={(v) => setProfileId(v)} placeholder="Approved baseline"
            options={(profiles.data || []).map((p) => ({ value: p.id, label: `${ver(p.rig_version)} · ${p.status} · ${p.camera_ids.length} cams` }))} />
  );
  if (rig.error) {
    return (
      <div className="space-y-3">
        <div className="flex items-center gap-2">{profileSelect}<Button onClick={onWorkflow}>Open the calibration workflow</Button></div>
        <ErrorBox error={rig.error} />
      </div>
    );
  }
  if (!r) return <div className="text-ink-muted">Loading…</div>;
  const cams = r.cameras.map((c) => c.camera_id);
  const selRig: SpatialRigCamera | undefined = r.cameras.find((c) => c.camera_id === sel);
  const selCmp = cmp.data?.cameras.find((c) => c.camera_id === sel);
  const pickedPair = (pairs.data || []).find((p) => `${p.a}|${p.b}` === pick);
  const pickedDelta = (cmp.data?.pairs || []).find((p) => `${p.a}|${p.b}` === pick);
  const warn = r.validation.checks.filter((c) => c.level === "warning").length;
  const flagged = cmp.data?.cameras.filter((c) => c.status === "moved").length ?? 0;

  const comps = r.graph?.components?.length ?? null;
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        {profileSelect}
        <span className="text-xs text-ink-faint">T_cam_world maps world → camera; T_a_b maps camera b → camera a.</span>
        <span className="flex-1" />
        <Button kind="primary" role="operator" disabled={live.isPending} onClick={() => live.mutate()} title="Grab frames of the fixed targets from the live streams and check every camera">Run spatial check (live)</Button>
        <a className="rounded-md border border-line-strong bg-surface-2 px-3.5 py-1.5 text-sm hover:bg-surface-3" href={`/api/spatial/pairs?format=csv${profileId ? `&profile_id=${profileId}` : ""}`}>Pairs CSV</a>
      </div>
      {r.profile.status !== "approved" && (
        <div className="rounded border border-warning/50 bg-warning/10 px-3 py-2 text-sm text-warning">◐ Showing {ver(r.profile.rig_version)} ({r.profile.status}). It is not the baseline until an approver approves it.</div>
      )}
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <Stat label={r.profile.status === "approved" ? "Baseline" : "Profile"} value={ver(r.profile.rig_version)}
              sub={r.profile.status === "approved" ? `approved ${when(r.profile.approved_at)}` : r.profile.status} />
        <Stat label="Cameras / pairs" value={`${cams.length} / ${(pairs.data || []).length}`} tone={r.missing_cameras.length || (comps ?? 1) > 1 ? "warn" : undefined}
              sub={[r.world_frame.defined_by ? `world from ${r.world_frame.defined_by}` : null, comps != null ? `${comps} graph component${comps > 1 ? "s" : ""}` : null,
                    r.missing_cameras.length ? `missing: ${r.missing_cameras.join(", ")}` : null].filter(Boolean).join(" · ") || undefined} />
        <Stat label="Geometry" value={r.validation.ok ? (warn ? `${warn} warning${warn > 1 ? "s" : ""}` : "OK") : "Errors"} tone={r.validation.ok ? (warn ? "warn" : undefined) : "bad"}
              sub={r.pose_graph?.after ? `pose graph: max link error ${fmt(r.pose_graph.after.max_mm as number, 1)} mm` : undefined} />
        <Stat label="Moved in selected check" value={cmp.data ? flagged : "—"} tone={flagged ? "bad" : undefined} sub={cmp.data ? `check #${cmp.data.verification.id} · ${when(cmp.data.verification.ts)}` : "no check yet"} />
      </div>
      {(live.error || checkJob) && (
        <Card title="Live spatial check">
          <ErrorBox error={live.error} />
          <JobPanel jobId={checkJob} onDone={(j) => { if (j.result?.verification_id) setVid(j.result.verification_id); refresh(); }} />
        </Card>
      )}
      {r.validation.checks.length > 0 && (
        <Card title="Geometry checks">
          <ul className="space-y-1 text-sm">
            {r.validation.checks.map((c, i) => (
              <li key={i} className={c.level === "error" ? "text-critical" : "text-warning"}>{c.level === "error" ? "✕" : "◐"} {c.cameras.join(", ")}: {c.message}</li>
            ))}
          </ul>
        </Card>
      )}

      <div className="grid gap-4 xl:grid-cols-[1fr_340px]">
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <Select value={shownVid || ""} onChange={(v) => setVid(v)} placeholder="Movement check…"
                    options={list.map((v) => ({ value: v.id, label: `#${v.id} · ${when(v.ts)} · ${ver(v.baseline_version)}${v.summary?.counts?.moved ? ` · ${v.summary.counts.moved} moved` : ""}` }))} />
            {(["both", "baseline", "current"] as const).map((m) => (
              <button key={m} onClick={() => setShow(m)} className={`rounded border px-2 py-1 text-xs ${show === m ? "border-accent bg-accent/20" : "border-line-strong"}`}>
                {m === "both" ? "Baseline + current" : m === "baseline" ? "Baseline" : "Current"}
              </button>
            ))}
            <label className="flex items-center gap-1"><input type="checkbox" checked={labels} onChange={(e) => setLabels(e.target.checked)} /> labels</label>
            <label className="flex items-center gap-1"><input type="checkbox" checked={axes} onChange={(e) => setAxes(e.target.checked)} /> camera axes</label>
          </div>
          <div className="h-[64vh] overflow-hidden rounded-lg border border-line bg-[#141414]">
            <Scene rig={r} cmp={cmp.data} show={show} sel={sel} onSelect={setSel} labels={labels} axes={axes} />
          </div>
          <div className="flex flex-wrap gap-3 text-xs text-ink-muted">
            {(["stable", "watch", "moved", "optics_changed", "not_verified"] as const).map((s) => (
              <span key={s} className="flex items-center gap-1"><span className="h-0.5 w-5" style={{ background: MOVE_META[s].hex }} aria-hidden />{MOVE_META[s].label}</span>
            ))}
            <span className="flex items-center gap-1"><span className="h-0.5 w-5 border-t border-dashed border-ink-muted" aria-hidden />baseline pose of a Moved / Watch camera (solid = measured now, line = displacement)</span>
            <span className="flex items-center gap-1"><span className="h-0.5 w-5" style={{ background: "#f5d90a" }} aria-hidden />world reference checkerboard</span>
            <span>camera axes: <span className="text-[#e5484d]">x right</span> · <span className="text-[#30a46c]">y down</span> · <span className="text-[#4f8ff7]">z viewing direction</span></span>
          </div>
        </div>
        <div className="space-y-4">
          <Card title={sel || "Camera"}>
            {!selRig ? <div className="text-sm text-ink-muted">Click a camera.</div> : (
              <dl className="grid grid-cols-2 gap-y-1 text-sm">
                <dt className="text-ink-faint">Status</dt><dd><MoveChip status={(selCmp?.status || r.latest_movement[selRig.camera_id]?.status) as MoveStatus} small /></dd>
                <dt className="text-ink-faint">RMS</dt><dd>{fmt(selRig.rms_px, 3, " px")}</dd>
                <PoseRows p={selRig} label={`Baseline ${ver(r.profile.rig_version)}`} />
                {selCmp?.current && <PoseRows p={selCmp.current} label={`Measured in check #${cmp.data?.verification.id}`} />}
                {selCmp?.d_trans_mm != null && (
                  <>
                    <dt className="col-span-2 mt-2 text-[11px] font-medium uppercase tracking-wider text-ink-faint">Change</dt>
                    <dt className="text-ink-faint">Δ position</dt><dd>{fmt(selCmp.d_trans_mm, 2, " mm")}</dd>
                    <dt className="text-ink-faint">Δ X, Y, Z (mm)</dt><dd className="font-mono text-xs">{xyz(selCmp.d_position_mm, 2)}</dd>
                    <dt className="text-ink-faint">Δ rotation</dt><dd>{fmt(selCmp.d_rot_deg, 3, "°")}</dd>
                  </>
                )}
              </dl>
            )}
            {selRig && (
              <details className="mt-3 text-sm" open>
                <summary className="cursor-pointer text-xs font-medium uppercase tracking-wider text-ink-faint">Transforms</summary>
                <div className="mt-2 space-y-2">
                  <div className="text-xs text-ink-faint">Rotation R (world → camera)</div>
                  <Matrix m={selRig.T_cam_world.slice(0, 3).map((row) => row.slice(0, 3))} raw />
                  <div className="text-xs text-ink-faint">Translation t (mm) · camera centre C = −Rᵀt = ({xyz(selRig.position_mm, 1)}) mm</div>
                  <div className="font-mono text-xs">{xyz(selRig.T_cam_world.slice(0, 3).map((row) => row[3] * 1000), 2)}</div>
                  <div className="text-xs text-ink-faint">T_world_cam (camera → world; translation mm)</div>
                  <Matrix m={selRig.T_world_cam} />
                  <div className="text-xs text-ink-faint">T_cam_world (world → camera; translation mm)</div>
                  <Matrix m={selRig.T_cam_world} />
                  <div className="text-xs text-ink-faint">To the other cameras (T_{selRig.camera_id}→other: distance, rotation, confidence; click for the matrix)</div>
                  <ul className="max-h-48 space-y-0.5 overflow-auto text-xs">
                    {(pairs.data || []).filter((p) => p.a === selRig.camera_id || p.b === selRig.camera_id).map((p) => {
                      const other = p.a === selRig.camera_id ? p.b : p.a;
                      return (
                        <li key={other}>
                          <button className="hover:text-accent" onClick={() => setPick(`${p.a}|${p.b}`)}>
                            {other}: {fmt(p.baseline_mm, 1)} mm · {fmt(p.rotation_deg, 2)}° · {p.confidence?.level ?? "—"}{p.confidence?.link === "direct" ? ` (${p.confidence.shared_frames} shared frames)` : " (indirect)"}
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                </div>
              </details>
            )}
          </Card>
          <Card title="Automatic coordinate update">
            {cmp.data ? <UpdatePanel cmp={cmp.data} onDone={refresh} /> : <div className="text-sm text-ink-muted">Run a movement check (Monitoring page) or a live spatial check first.</div>}
          </Card>
          <WatchCard />
        </div>
      </div>

      <Card title="Camera positions and orientations (world frame)">
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead><tr>{["Camera", "X mm", "Y mm", "Z mm", "Heading", "Pitch", "Roll", "Rotation (axis-angle)", "Reproj. error", "Status", "Δ position", "Δ rotation", "Δ X, Y, Z mm"].map((h) => <th key={h} className={th}>{h}</th>)}</tr></thead>
            <tbody>
              {r.cameras.map((c) => {
                const m = cmp.data?.cameras.find((x) => x.camera_id === c.camera_id);
                return (
                  <tr key={c.camera_id} onClick={() => setSel(c.camera_id)} className={`cursor-pointer border-t border-line hover:bg-surface-2 ${sel === c.camera_id ? "bg-surface-3" : ""}`}>
                    <td className={`${td} font-semibold`}>{c.camera_id}</td>
                    {c.position_mm.map((v, i) => <td key={i} className={`${td} tabular-nums`}>{fmt(v, 1)}</td>)}
                    <td className={`${td} tabular-nums`}>{fmt(c.heading_deg, 2, "°")}</td>
                    <td className={`${td} tabular-nums`}>{fmt(c.pitch_deg, 2, "°")}</td>
                    <td className={`${td} tabular-nums`}>{fmt(c.roll_deg, 2, "°")}</td>
                    <td className={`${td} tabular-nums`}>{fmt((2 * Math.acos(Math.min(1, Math.abs(c.quaternion_wxyz[0]))) * 180) / Math.PI, 2, "°")}</td>
                    <td className={`${td} tabular-nums`}>{fmt(c.rms_px, 3, " px")}</td>
                    <td className={td}><MoveChip status={(m?.status || r.latest_movement[c.camera_id]?.status) as MoveStatus} small /></td>
                    <td className={`${td} tabular-nums`}>{fmt(m?.d_trans_mm, 2, " mm")}</td>
                    <td className={`${td} tabular-nums`}>{fmt(m?.d_rot_deg, 3, "°")}</td>
                    <td className={`${td} font-mono text-xs`}>{xyz(m?.d_position_mm, 1)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Card>

      <div className="grid gap-4 xl:grid-cols-[1fr_420px]">
        <Card title={`Camera-pair relations (${(pairs.data || []).length})`}>
          {pairs.data ? <PairMatrix cams={cams} pairs={pairs.data} changed={changed} onPick={setPick} picked={pick} /> : <Empty>Loading…</Empty>}
        </Card>
        <Card title={pickedPair ? `T_${pickedPair.a}_${pickedPair.b}` : "Pair transform"}>
          {!pickedPair ? <div className="text-sm text-ink-muted">Click a cell of the matrix.</div> : (
            <div className="space-y-2 text-sm">
              <p className="text-xs text-ink-faint">Maps points from {pickedPair.b}'s frame into {pickedPair.a}'s frame (translation column in mm).</p>
              <Matrix m={pickedPair.T_a_b} />
              {pickedPair.T_b_a && (
                <>
                  <p className="text-xs text-ink-faint">T_{pickedPair.a}→{pickedPair.b} = T_world→{pickedPair.b} · T_{pickedPair.a}→world: maps {pickedPair.a} points into {pickedPair.b} (its inverse).</p>
                  <Matrix m={pickedPair.T_b_a} />
                </>
              )}
              <dl className="grid grid-cols-2 gap-y-1">
                {pickedPair.confidence && (
                  <>
                    <dt className="text-ink-faint">Confidence</dt>
                    <dd>{pickedPair.confidence.level} · {pickedPair.confidence.link === "direct" ? `${pickedPair.confidence.shared_frames} shared board frames` : "via other cameras"}{pickedPair.confidence.rms_px != null ? ` · ${fmt(pickedPair.confidence.rms_px, 2)} px` : ""}</dd>
                  </>
                )}
                <dt className="text-ink-faint">Distance</dt><dd>{fmt(pickedPair.baseline_mm, 1, " mm")}</dd>
                <dt className="text-ink-faint">Relative rotation</dt><dd>{fmt(pickedPair.rotation_deg, 3, "°")}</dd>
                <dt className="text-ink-faint">Angle between optical axes</dt><dd>{fmt(pickedPair.axis_angle_deg, 2, "°")}</dd>
                {pickedDelta && (
                  <>
                    <dt className="text-ink-faint">Change in check</dt>
                    <dd className={changed.has(pick || "") ? "text-critical" : ""}>{fmt(pickedDelta.d_trans_mm, 2, " mm")} / {fmt(pickedDelta.d_rot_deg, 3, "°")}</dd>
                  </>
                )}
              </dl>
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}
