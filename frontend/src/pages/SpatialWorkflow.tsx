// Checkerboard spatial calibration, step by step: cameras, checkerboard, intrinsics,
// extrinsics (two cameras first, then all), global optimisation, movement checks,
// spatial update, validation and history. Every step calls the existing jobs and APIs;
// nothing here computes or invents a pose.
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, can, getToken, post } from "../api/client";
import type {
  BoardPose, Camera, Checkerboard, Job, Profile, ProfileSummary, Session, SessionType, SpatialPlan, SpatialRig, Verification,
} from "../api/types";
import { Button, Card, ErrorBox, fmt, inputCls, JobPanel, MoveChip, Select, td, th, ver, when } from "../components/ui";

const LS = "vrcs.spatial.workflow";
type Saved = { cams: string[]; board: number | ""; sessions: Partial<Record<SessionType, string>>; rigProfile: number | null; pose: BoardPose };
const ZERO_POSE: BoardPose = { position_m: [0, 0, 0], rotation_deg: [0, 0, 0] };

function load(): Saved {
  try {
    return { cams: [], board: "", sessions: {}, rigProfile: null, pose: ZERO_POSE, ...JSON.parse(localStorage.getItem(LS) || "{}") };
  } catch {
    return { cams: [], board: "", sessions: {}, rigProfile: null, pose: ZERO_POSE };
  }
}

function Step({ n, title, children, actions }: { n: number; title: string; children: ReactNode; actions?: ReactNode }) {
  return <Card title={<span><span className="mr-2 text-ink-faint">{n}</span>{title}</span>} actions={actions}>{children}</Card>;
}

function Num({ value, onChange, step = 1, w = "w-20" }: { value: number; onChange: (v: number) => void; step?: number; w?: string }) {
  return <input type="number" step={step} value={value} onChange={(e) => onChange(Number(e.target.value))} className={`${inputCls} ${w}`} />;
}

/** One calibration session: create it, bring in images, detect the checkerboard, see what each camera found. */
function SessionStep({ type, cams, board, sid, setSid, hint }: {
  type: SessionType; cams: string[]; board: number | ""; sid: string | undefined; setSid: (s: string | undefined) => void; hint: string;
}) {
  const qc = useQueryClient();
  const [job, setJob] = useState<string | null>(null);
  const [source, setSource] = useState("");
  const [upCam, setUpCam] = useState("");
  const list = useQuery({ queryKey: ["sessions", type], queryFn: () => api<Session[]>(`/api/sessions?type=${type}`) });
  const s = useQuery({ queryKey: ["session", sid], queryFn: () => api<Session>(`/api/sessions/${sid}`), enabled: !!sid });
  const create = useMutation({
    mutationFn: () => post<Session>("/api/sessions", { type, camera_ids: cams, board_id: board, notes: "spatial sync (checkerboard)" }),
    onSuccess: (r) => { setSid(r.id); qc.invalidateQueries({ queryKey: ["sessions", type] }); },
  });
  const run = useMutation({ mutationFn: ({ path, body }: { path: string; body: unknown }) => post<Job>(`/api/sessions/${sid}/${path}`, body), onSuccess: (j) => setJob(j.job_id) });
  const upload = useMutation({
    mutationFn: async (files: FileList) => {
      const fd = new FormData();
      fd.append("camera_id", upCam || s.data?.cameras[0]?.camera_id || "");
      Array.from(files).forEach((f) => fd.append("files", f));
      const t = getToken();
      return api(`/api/sessions/${sid}/upload`, { method: "POST", body: fd, headers: t ? { Authorization: `Bearer ${t.access_token}` } : {} });
    },
    onSuccess: () => s.refetch(),
  });
  const sess = s.data;
  const wrongBoard = sess && board && sess.board?.id !== board;
  return (
    <div className="space-y-2 text-sm">
      <p className="text-xs text-ink-faint">{hint}</p>
      <div className="flex flex-wrap items-center gap-2">
        <Select value={sid || ""} onChange={(v) => setSid(v || undefined)} placeholder={`${type} session…`}
                options={(list.data || []).map((x) => ({ value: x.id, label: `${x.id} · ${x.cameras.length} cams · ${x.board?.board_id || "?"} · ${x.status || ""}` }))} />
        <Button role="operator" disabled={!cams.length || !board || create.isPending} onClick={() => create.mutate()}
                title={!board ? "Configure the checkerboard first" : !cams.length ? "Select cameras first" : undefined}>New session ({cams.length} cams)</Button>
      </div>
      <ErrorBox error={create.error} />
      {wrongBoard && <div className="text-warning">◐ This session uses board {sess.board?.board_id}, not the selected checkerboard.</div>}
      {sess && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <input className={`${inputCls} min-w-0 flex-1`} value={source} onChange={(e) => setSource(e.target.value)} placeholder="Folder with one CAM_xx sub-folder per camera" />
            <Button role="operator" disabled={!source} onClick={() => run.mutate({ path: "import", body: { source } })}>Upload Calibration Images</Button>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="text-ink-muted">or upload files to</span>
            <Select value={upCam || sess.cameras[0]?.camera_id || ""} onChange={setUpCam} options={sess.cameras.map((c) => ({ value: c.camera_id, label: c.camera_id }))} />
            <label className={`rounded border border-line-strong bg-surface-2 px-2 py-1 ${can("operator") ? "cursor-pointer hover:bg-surface-3" : "opacity-40"}`}>
              Choose images
              <input type="file" multiple accept="image/*,video/*" className="hidden" disabled={!can("operator")} onChange={(e) => e.target.files && upload.mutate(e.target.files)} />
            </label>
            {upload.isSuccess && <span className="text-good">✓ uploaded</span>}
          </div>
          <ErrorBox error={upload.error || run.error} />
          <div className="flex items-center gap-2">
            <Button role="operator" onClick={() => run.mutate({ path: "detect", body: {} })}>Detect Checkerboard</Button>
            <span className="text-xs text-ink-faint">cv2.findChessboardCorners + cornerSubPix; a frame counts only when the whole inner-corner grid is found.</span>
          </div>
          <JobPanel jobId={job} onDone={() => { s.refetch(); qc.invalidateQueries({ queryKey: ["sessions", type] }); }} />
          <table className="w-full text-xs">
            <thead><tr>{["Camera", "Frames", "Board found / kept", ""].map((h) => <th key={h} className={th}>{h}</th>)}</tr></thead>
            <tbody>
              {sess.cameras.map((c) => (
                <tr key={c.camera_id} className="border-t border-line">
                  <td className={td}>{c.camera_id}</td>
                  <td className={`${td} tabular-nums`}>{c.frames_total ?? "—"}</td>
                  <td className={`${td} tabular-nums`}>{c.frames_kept ?? "—"}</td>
                  <td className={td}>{c.frames_kept === 0 ? <span className="text-critical">no usable view</span> : null}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </div>
  );
}

function IntrinsicTable({ profileId }: { profileId: number }) {
  const p = useQuery({ queryKey: ["profile", profileId], queryFn: () => api<Profile>(`/api/profiles/${profileId}`) });
  if (!p.data) return null;
  const d = (x: Record<string, number | string>, k: string) => (typeof x[k] === "number" ? fmt(x[k] as number, 5) : "—");
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs tabular-nums">
        <thead><tr>{["Camera", "fx", "fy", "cx", "cy", "k1", "k2", "p1", "p2", "k3", "Reproj. RMS", "Views"].map((h) => <th key={h} className={th}>{h}</th>)}</tr></thead>
        <tbody>
          {p.data.document.cameras.map((c) => (
            <tr key={c.camera_id} className="border-t border-line">
              <td className={`${td} font-semibold`}>{c.camera_id}</td>
              <td className={td}>{fmt(c.K[0][0], 2)}</td><td className={td}>{fmt(c.K[1][1], 2)}</td>
              <td className={td}>{fmt(c.K[0][2], 2)}</td><td className={td}>{fmt(c.K[1][2], 2)}</td>
              {["k1", "k2", "p1", "p2", "k3"].map((k) => <td key={k} className={td}>{d(c.dist, k)}</td>)}
              <td className={td}>{fmt(c.rms_px, 3, " px")}</td>
              <td className={td}>{c.n_obs ?? "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="mt-1 text-[11px] text-ink-faint">K = [[fx, 0, cx], [0, fy, cy], [0, 0, 1]] in pixels; radial k1 k2 k3, tangential p1 p2 (OpenCV model). {ver(p.data.rig_version)} · {p.data.status}</p>
    </div>
  );
}

/** Validation of one rig profile: success only when every camera is solved, connected and the geometry checks pass. */
export function ValidationPanel({ profileId, selected }: { profileId: number; selected: string[] }) {
  const rig = useQuery({ queryKey: ["spatial-rig", profileId], queryFn: () => api<SpatialRig>(`/api/spatial/rig?profile_id=${profileId}`) });
  const r = rig.data;
  if (rig.error) return <ErrorBox error={rig.error} />;
  if (!r) return <div className="text-sm text-ink-muted">Loading…</div>;
  const solved = new Set(r.cameras.map((c) => c.camera_id));
  const missing = selected.filter((c) => !solved.has(c));
  const comps = r.graph?.components || [];
  const errors = r.validation.checks.filter((c) => c.level === "error");
  const ok = r.validation.ok && comps.length <= 1 && missing.length === 0 && r.world_frame.defined_by === "world_ref";
  const rms = r.cameras.map((c) => c.rms_px).filter((v): v is number => v != null);
  const quality = (v: number | null) => (v == null ? "—" : v < 0.5 ? "good" : v < 1.0 ? "fair" : "poor");
  return (
    <div className="space-y-2 text-sm">
      <div className={`rounded border px-3 py-2 ${ok ? "border-good/50 bg-good/10 text-good" : "border-warning/50 bg-warning/10 text-warning"}`}>
        {ok ? "✓ Validated: every selected camera is solved in one connected graph, the world frame comes from the reference board and the geometry checks pass."
          : "◐ Not validated yet: see the items below."}
      </div>
      <dl className="grid grid-cols-2 gap-y-1">
        <dt className="text-ink-faint">Profile</dt><dd>{ver(r.profile.rig_version)} · {r.profile.status}</dd>
        <dt className="text-ink-faint">Global reprojection (mean / p95)</dt><dd>{fmt(r.profile.mean_reproj_px, 3, " px")} / {fmt(r.profile.p95_reproj_px, 3, " px")} · {quality(r.profile.mean_reproj_px)}</dd>
        <dt className="text-ink-faint">Per-camera RMS (worst)</dt><dd>{rms.length ? fmt(Math.max(...rms), 3, " px") : "—"}</dd>
        <dt className="text-ink-faint">World frame from</dt><dd>{r.world_frame.defined_by || "—"}{r.world_reference ? ` · ${r.world_reference.board_id} seen by ${r.world_reference.seen_by.length}` : ""}</dd>
        <dt className="text-ink-faint">Graph components</dt><dd className={comps.length > 1 ? "text-critical" : ""}>{comps.length || "—"}{comps.length > 1 ? ` (disconnected: ${comps.slice(1).flat().join(", ")})` : ""}</dd>
        <dt className="text-ink-faint">Missing / failed cameras</dt><dd className={missing.length ? "text-critical" : ""}>{missing.join(", ") || "none"}</dd>
        <dt className="text-ink-faint">Not in this profile (inventory)</dt><dd>{r.missing_cameras.join(", ") || "none"}</dd>
      </dl>
      {errors.map((c, i) => <div key={i} className="text-critical">✕ {c.cameras.join(", ")}: {c.message}</div>)}
      {r.validation.checks.filter((c) => c.level === "warning").map((c, i) => <div key={i} className="text-warning">◐ {c.cameras.join(", ")}: {c.message}</div>)}
    </div>
  );
}

export default function SpatialWorkflow({ onShowRig }: { onShowRig: (profileId: number) => void }) {
  const qc = useQueryClient();
  const [st, setSt] = useState<Saved>(load);
  useEffect(() => localStorage.setItem(LS, JSON.stringify(st)), [st]);
  const set = (p: Partial<Saved>) => setSt((s) => ({ ...s, ...p }));
  const setSid = (t: SessionType) => (sid: string | undefined) => setSt((s) => ({ ...s, sessions: { ...s.sessions, [t]: sid } }));

  const cams = useQuery({ queryKey: ["cameras"], queryFn: () => api<Camera[]>("/api/cameras") });
  const boards = useQuery({ queryKey: ["checkerboards"], queryFn: () => api<Checkerboard[]>("/api/spatial/checkerboards") });
  const cfg = useQuery({ queryKey: ["settings"], queryFn: () => api<any>("/api/settings") });
  const rigProfiles = useQuery({ queryKey: ["profiles", "rig"], queryFn: () => api<ProfileSummary[]>("/api/profiles?kind=rig") });
  const intrProfiles = useQuery({ queryKey: ["profiles", "intrinsic"], queryFn: () => api<ProfileSummary[]>("/api/profiles?kind=intrinsic") });

  // Checkerboard form
  const [cb, setCb] = useState({ board_id: "CHECKERBOARD_9X6", inner_cols: 9, inner_rows: 6, square_mm: 60 });
  const addBoard = useMutation({
    mutationFn: () => post<Checkerboard>("/api/spatial/checkerboards", cb),
    onSuccess: (b) => { set({ board: b.id }); qc.invalidateQueries({ queryKey: ["checkerboards"] }); },
  });
  const board = (boards.data || []).find((b) => b.id === st.board);
  useEffect(() => {
    const p = cfg.data?.world?.reference_board_pose;
    if (p && JSON.stringify(st.pose) === JSON.stringify(ZERO_POSE)) set({ pose: { position_m: p.position_m, rotation_deg: p.rotation_deg } });
  }, [cfg.data]); // eslint-disable-line react-hooks/exhaustive-deps

  // Jobs
  const [intrJob, setIntrJob] = useState<string | null>(null);
  const [intrProfile, setIntrProfile] = useState<number | null>(null);
  const [extJob, setExtJob] = useState<string | null>(null);
  const [verJob, setVerJob] = useState<string | null>(null);
  const [liveJob, setLiveJob] = useState<string | null>(null);
  const [vid, setVid] = useState<number | null>(null);
  const [single, setSingle] = useState(false);
  const [updJob, setUpdJob] = useState<string | null>(null);
  const [saveSel, setSaveSel] = useState<number | "">("");

  const intrinsic = useMutation({ mutationFn: () => post<Job>("/api/calibrate/intrinsic", { session_id: st.sessions.intrinsic }), onSuccess: (j) => setIntrJob(j.job_id) });
  const extrinsic = useMutation({
    mutationFn: (global: boolean) => post<Job>("/api/calibrate/extrinsic", {
      session_id: st.sessions.extrinsic, world_ref_session_id: st.sessions.world_ref, world_ref_pose: st.pose,
      camera_ids: global ? undefined : st.cams.slice(0, 2), pose_graph: global,
    }),
    onSuccess: (j) => setExtJob(j.job_id),
  });
  const verify = useMutation({ mutationFn: () => post<Job>("/api/verify", { session_id: st.sessions.verification }), onSuccess: (j) => setVerJob(j.job_id) });
  const live = useMutation({ mutationFn: () => post<Job>("/api/spatial/check", {}), onSuccess: (j) => setLiveJob(j.job_id) });
  const check = useQuery({ queryKey: ["verification", vid], queryFn: () => api<Verification>(`/api/verifications/${vid}`), enabled: !!vid });
  const planBody = { verification_id: vid, min_targets: single ? 1 : undefined };
  const plan = useQuery({ queryKey: ["spatial-plan", vid, single], queryFn: () => post<SpatialPlan>("/api/spatial/plan", planBody), enabled: !!vid });
  const update = useMutation({ mutationFn: () => post<Job>("/api/spatial/update", planBody), onSuccess: (j) => setUpdJob(j.job_id) });
  const approve = useMutation({
    mutationFn: (pid: number) => post(`/api/profiles/${pid}/approve`),
    onSuccess: () => ["profiles", "spatial-rig", "spatial-pairs", "overview"].forEach((k) => qc.invalidateQueries({ queryKey: [k] })),
  });

  const allCams = (cams.data || []).filter((c) => c.active !== false).map((c) => c.id);
  const toggle = (c: string) => set({ cams: st.cams.includes(c) ? st.cams.filter((x) => x !== c) : [...st.cams, c].sort() });
  const drafts = (rigProfiles.data || []).filter((p) => p.status === "draft");
  const th_ = cfg.data?.monitoring?.thresholds;
  const latestIntr = useMemo(() => (intrProfiles.data || []).find((p) => p.status === "approved") || (intrProfiles.data || [])[0], [intrProfiles.data]);

  return (
    <div className="grid gap-4 xl:grid-cols-2">
      <Step n={1} title="Camera Configuration">
        <p className="mb-2 text-xs text-ink-faint">Pick the cameras to calibrate. Validate with two neighbouring cameras first, then select all 16. IDs and IPs come from the camera inventory (Setup page); nothing is assumed about their positions.</p>
        <div className="mb-2 flex gap-2">
          <Button kind="ghost" onClick={() => set({ cams: allCams })}>All ({allCams.length})</Button>
          <Button kind="ghost" onClick={() => set({ cams: allCams.slice(0, 2) })}>First two</Button>
          <Button kind="ghost" onClick={() => set({ cams: [] })}>None</Button>
        </div>
        <div className="grid grid-cols-2 gap-1 text-sm sm:grid-cols-4">
          {(cams.data || []).map((c) => (
            <label key={c.id} className="flex items-center gap-1.5" title={`${c.ip}${c.mount_label ? ` · ${c.mount_label}` : ""}`}>
              <input type="checkbox" checked={st.cams.includes(c.id)} onChange={() => toggle(c.id)} /> {c.id}
            </label>
          ))}
        </div>
        <div className="mt-2 text-xs text-ink-muted">{st.cams.length} selected{st.cams.length === 2 ? " · two-camera validation" : ""}</div>
      </Step>

      <Step n={2} title="Checkerboard Configuration">
        <div className="space-y-2 text-sm">
          <div className="flex flex-wrap items-end gap-2">
            <label className="flex flex-col text-xs text-ink-faint">Board id<input className={`${inputCls} w-44`} value={cb.board_id} onChange={(e) => setCb({ ...cb, board_id: e.target.value })} /></label>
            <label className="flex flex-col text-xs text-ink-faint">Inner corners (cols)<Num value={cb.inner_cols} onChange={(v) => setCb({ ...cb, inner_cols: v })} /></label>
            <label className="flex flex-col text-xs text-ink-faint">Inner corners (rows)<Num value={cb.inner_rows} onChange={(v) => setCb({ ...cb, inner_rows: v })} /></label>
            <label className="flex flex-col text-xs text-ink-faint">Square (mm, measured)<Num value={cb.square_mm} step={0.01} w="w-24" onChange={(v) => setCb({ ...cb, square_mm: v })} /></label>
            <Button kind="primary" role="operator" onClick={() => addBoard.mutate()}>Configure Checkerboard</Button>
          </div>
          {(cb.inner_cols + cb.inner_rows) % 2 === 0 && <div className="text-xs text-warning">◐ {cb.inner_cols} × {cb.inner_rows} looks the same turned 180°: usable for intrinsics only. Use one odd and one even count (e.g. 9 × 6).</div>}
          <ErrorBox error={addBoard.error} />
          {addBoard.data?.warning && <div className="text-xs text-warning">◐ {addBoard.data.warning}</div>}
          <div className="flex flex-wrap items-center gap-2">
            <Select value={st.board} onChange={(v) => set({ board: v })} placeholder="Registered checkerboards…"
                    options={(boards.data || []).map((b) => ({ value: b.id, label: `${b.board_id} v${b.version ?? ""} · ${b.inner_cols}×${b.inner_rows} · ${b.square_mm} mm${b.orientation_ambiguous ? " · symmetric" : ""}` }))} />
            {board && <a className="text-xs text-accent hover:underline" href={`/api/boards/${board.id}/image.png`} target="_blank" rel="noreferrer">printable image</a>}
            {board && <span className="text-xs text-ink-faint">{fmt(board.size_mm[0], 0)} × {fmt(board.size_mm[1], 0)} mm</span>}
          </div>
          <div className="rounded border border-line p-2">
            <div className="mb-1 text-xs font-medium text-ink-muted">World reference board pose (measured in the lab)</div>
            <p className="mb-2 text-[11px] text-ink-faint">Centre of the fixed reference checkerboard in world metres (origin = capture volume centre, Z up) and its rotation (rx, ry, rz)° from "lying face up, rows along +X". It defines the world frame; it is not assumed to be at the origin. Default from world.reference_board_pose in settings.yaml.</p>
            {(["position_m", "rotation_deg"] as const).map((k) => (
              <div key={k} className="mb-1 flex items-center gap-1 text-xs">
                <span className="w-24 text-ink-faint">{k === "position_m" ? "X, Y, Z (m)" : "rx, ry, rz (°)"}</span>
                {[0, 1, 2].map((i) => (
                  <Num key={i} value={st.pose[k][i]} step={k === "position_m" ? 0.001 : 0.1} onChange={(v) => {
                    const a = [...st.pose[k]] as [number, number, number];
                    a[i] = v;
                    set({ pose: { ...st.pose, [k]: a } });
                  }} />
                ))}
              </div>
            ))}
          </div>
        </div>
      </Step>

      <Step n={3} title="Intrinsic Calibration">
        <div className="space-y-2">
          <div className="text-xs text-ink-muted">
            Existing intrinsics are reused automatically (newest approved intrinsic or rig profile per camera)
            {latestIntr ? `: latest ${ver(latestIntr.rig_version)} (${latestIntr.status}, ${latestIntr.camera_ids.length} cameras, ${fmt(latestIntr.mean_reproj_px, 3, " px")}).` : ": none yet, calibrate below."}
          </div>
          <SessionStep type="intrinsic" cams={st.cams} board={st.board} sid={st.sessions.intrinsic} setSid={setSid("intrinsic")}
                       hint="Hold the board close to each camera: 15–30 views covering the whole image, tilted up to ~45°, every inner corner visible." />
          <div className="flex items-center gap-2">
            <Button kind="primary" role="operator" disabled={!st.sessions.intrinsic} onClick={() => intrinsic.mutate()}>Start Intrinsic Calibration</Button>
            {intrProfile && <Button role="approver" onClick={() => approve.mutate(intrProfile)}>Approve intrinsics</Button>}
          </div>
          <ErrorBox error={intrinsic.error} />
          <JobPanel jobId={intrJob} onDone={(j) => { setIntrProfile(j.result?.profile_id ?? null); qc.invalidateQueries({ queryKey: ["profiles"] }); }} />
          {intrProfile && <IntrinsicTable profileId={intrProfile} />}
        </div>
      </Step>

      <Step n={4} title="Extrinsic Calibration">
        <div className="space-y-3">
          <SessionStep type="extrinsic" cams={st.cams} board={st.board} sid={st.sessions.extrinsic} setSid={setSid("extrinsic")}
                       hint="Carry the board through the volume. Every frame is saved by every camera at the same instant (temporal sync); show the board to neighbouring cameras together so the views link up." />
          <div className="border-t border-line pt-2" />
          <SessionStep type="world_ref" cams={st.cams} board={st.board} sid={st.sessions.world_ref} setSid={setSid("world_ref")}
                       hint="The fixed reference checkerboard at its measured pose (step 2). A few frames; at least one camera must see the whole board." />
          <div className="flex flex-wrap items-center gap-2">
            <Button kind="primary" role="operator" disabled={!st.sessions.extrinsic || !st.sessions.world_ref || st.cams.length < 2} onClick={() => extrinsic.mutate(false)}
                    title="solvePnP per view, chained through shared frames, bundle adjustment; on the first two selected cameras">Start Extrinsic Calibration ({st.cams.slice(0, 2).join(" + ") || "2 cams"})</Button>
          </div>
          <p className="text-xs text-ink-faint">Two-camera validation: compare the reported positions and distance with a tape measure before calibrating all cameras.</p>
        </div>
      </Step>

      <Step n={5} title="Multi-Camera Calibration">
        <div className="space-y-2 text-sm">
          <p className="text-xs text-ink-faint">All cameras of the extrinsic session: board poses chained through the camera graph (never mixing board frames without their transforms), pose-graph refinement over every camera pair, then bundle adjustment of all camera and board poses (Huber loss). The world frame comes from the reference board only.</p>
          <Button kind="primary" role="operator" disabled={!st.sessions.extrinsic || !st.sessions.world_ref} onClick={() => extrinsic.mutate(true)}>Start Global Optimization</Button>
          <ErrorBox error={extrinsic.error} />
          <JobPanel jobId={extJob} onDone={(j) => { set({ rigProfile: j.result?.profile_id ?? null }); qc.invalidateQueries({ queryKey: ["profiles"] }); }} />
          {st.rigProfile && (
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs text-ink-muted">Draft profile #{st.rigProfile}</span>
              <Button onClick={() => onShowRig(st.rigProfile!)}>Show in 3D</Button>
            </div>
          )}
        </div>
      </Step>

      <Step n={6} title="Calibration Validation">
        {st.rigProfile ? <ValidationPanel profileId={st.rigProfile} selected={st.cams} /> : <div className="text-sm text-ink-muted">Run extrinsic calibration first.</div>}
      </Step>

      <Step n={7} title="Movement Detection">
        <div className="space-y-2 text-sm">
          <p className="text-xs text-ink-faint">
            Network status alone cannot show that a camera moved: each check re-measures every camera against the fixed checkerboard and compares with the approved baseline.
            The first check after approval records where the board is. A camera that does not see the board, or fits it worse than the observation limit, is Not verified, never Moved.
            {th_ && ` Thresholds: Stable < ${th_.stable_mm} mm / ${th_.stable_deg}°, Moved ≥ ${th_.moved_mm} mm / ${th_.moved_deg}° (settings.yaml).`}
          </p>
          <SessionStep type="verification" cams={st.cams} board={st.board} sid={st.sessions.verification} setSid={setSid("verification")}
                       hint="Images of the fixed reference checkerboard, untouched since the baseline was approved." />
          <div className="flex flex-wrap gap-2">
            <Button kind="primary" role="operator" disabled={!st.sessions.verification} onClick={() => verify.mutate()}>Verify Camera Positions</Button>
            <Button role="operator" onClick={() => live.mutate()} title="Grab frames of the fixed board from every camera's live stream and check them">Detect Camera Movement (live)</Button>
          </div>
          <ErrorBox error={verify.error || live.error} />
          <JobPanel jobId={verJob} onDone={(j) => setVid(j.result?.verification_id ?? null)} />
          <JobPanel jobId={liveJob} onDone={(j) => setVid(j.result?.verification_id ?? null)} />
          {check.data && (
            <div className="overflow-x-auto">
              <div className="mb-1 text-xs text-ink-muted">Check #{check.data.id} · {when(check.data.ts)} · against {ver(check.data.baseline_version)}{check.data.is_reference ? " · reference check" : ""}</div>
              <table className="w-full text-xs tabular-nums">
                <thead><tr>{["Camera", "Status", "Δ position", "Δ rotation", "Reproj.", "Why"].map((h) => <th key={h} className={th}>{h}</th>)}</tr></thead>
                <tbody>
                  {(check.data.results || []).map((m) => (
                    <tr key={m.camera_id} className={`border-t border-line ${m.status === "moved" ? "bg-critical/10" : ""}`}>
                      <td className={`${td} font-semibold`}>{m.camera_id}</td>
                      <td className={td}><MoveChip status={m.status} small /></td>
                      <td className={td}>{fmt(m.d_trans_mm, 2, " mm")}</td>
                      <td className={td}>{fmt(m.d_rot_deg, 3, "°")}</td>
                      <td className={td}>{fmt(m.detail?.reproj_px, 2, " px")}</td>
                      <td className={`${td} text-ink-muted`}>{m.reasons.join("; ")}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </Step>

      <Step n={8} title="Update Spatial Relationships">
        {!vid ? <div className="text-sm text-ink-muted">Run a movement check first.</div> : (
          <div className="space-y-2 text-sm">
            <label className="flex items-center gap-2 text-xs">
              <input type="checkbox" checked={single} onChange={(e) => setSingle(e.target.checked)} />
              accept a pose from the one fixed checkerboard (default needs two targets per camera; otherwise recalibrate the moved camera selectively)
            </label>
            <ErrorBox error={plan.error} />
            {plan.data && (
              <>
                {plan.data.blocked.map((b) => <div key={b} className="text-critical">✕ {b}</div>)}
                {Object.entries(plan.data.updated).map(([c, u]) => <div key={c} className="text-good">✓ {c}: re-posed, {fmt(u.d_trans_mm, 1)} mm / {fmt(u.d_rot_deg, 2)}° from baseline, {fmt(u.reproj_px, 2)} px</div>)}
                {Object.entries(plan.data.skipped).map(([c, why]) => <div key={c} className="text-warning">◐ {c}: {why}</div>)}
                <div className="text-xs text-ink-muted">Other cameras keep their baseline poses exactly; {plan.data.comparison.pairs.length} pair transforms change. World frame stays the physical reference.</div>
              </>
            )}
            <Button kind="primary" role="operator" disabled={!plan.data?.ok || update.isPending} onClick={() => update.mutate()}>Update Spatial Calibration</Button>
            <ErrorBox error={update.error} />
            <JobPanel jobId={updJob} onDone={(j) => { set({ rigProfile: j.result?.profile_id ?? st.rigProfile }); qc.invalidateQueries({ queryKey: ["profiles"] }); }} />
            <p className="text-xs text-ink-faint">Creates a new draft version. The approved baseline is never overwritten; approve the draft in step 9.</p>
          </div>
        )}
      </Step>

      <Step n={9} title="Calibration History">
        <div className="space-y-2 text-sm">
          <div className="flex flex-wrap items-center gap-2">
            <Select value={saveSel} onChange={setSaveSel} placeholder="Draft to approve…"
                    options={drafts.map((p) => ({ value: p.id, label: `${ver(p.rig_version)} · ${fmt(p.mean_reproj_px, 3, " px")} · ${when(p.created_at)}` }))} />
            <Button kind="primary" role="approver" disabled={!saveSel || approve.isPending} onClick={() => saveSel && approve.mutate(saveSel)}
                    title="Approve the draft: it becomes the baseline, the previous one is superseded and kept read-only">Save Calibration Profile</Button>
          </div>
          <ErrorBox error={approve.error} />
          <div className="max-h-72 overflow-auto">
            <table className="w-full text-xs tabular-nums">
              <thead><tr>{["Version", "Status", "Cameras", "Mean px", "Created", "Approved", ""].map((h) => <th key={h} className={th}>{h}</th>)}</tr></thead>
              <tbody>
                {(rigProfiles.data || []).map((p) => (
                  <tr key={p.id} className="border-t border-line">
                    <td className={`${td} font-semibold`}>{ver(p.rig_version)}</td>
                    <td className={td}>{p.status}</td>
                    <td className={td}>{p.camera_ids.length}</td>
                    <td className={td}>{fmt(p.mean_reproj_px, 3)}</td>
                    <td className={td}>{when(p.created_at)}</td>
                    <td className={td}>{p.approved_by ? `${p.approved_by} · ${when(p.approved_at)}` : "—"}</td>
                    <td className={td}>
                      <button className="text-accent hover:underline" onClick={() => onShowRig(p.id)}>3D</button>{" · "}
                      <a className="text-accent hover:underline" href={`/api/profiles/${p.id}/export?format=json`}>JSON</a>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </Step>
    </div>
  );
}
