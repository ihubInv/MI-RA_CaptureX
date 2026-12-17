import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, post } from "../api/client";
import type { Job, Overview, Profile, ProfileSummary, Session } from "../api/types";
import { ver, Button, Card, Empty, ErrorBox, fmt, inputCls, JobPanel, PageTitle, Select, td, th, when } from "../components/ui";

const STATUS_CLS: Record<string, string> = {
  draft: "border-accent/60 text-accent",
  approved: "border-good/60 text-good",
  superseded: "border-line-strong text-ink-faint",
  rejected: "border-critical/60 text-critical",
};
const ProfileStatus = ({ s }: { s: string }) => <span className={`rounded border px-1.5 text-[11px] ${STATUS_CLS[s] || ""}`}>{s}</span>;

function RunPanel() {
  const qc = useQueryClient();
  const sessions = useQuery({ queryKey: ["sessions"], queryFn: () => api<Session[]>("/api/sessions") });
  const ov = useQuery({ queryKey: ["overview"], queryFn: () => api<Overview>("/api/overview") });
  const [job, setJob] = useState<string | null>(null);
  const [intr, setIntr] = useState("");
  const [model, setModel] = useState<"opencv5" | "rational8">("opencv5");
  const [ext, setExt] = useState("");
  const [wr, setWr] = useState("");
  const [selective, setSelective] = useState(false);
  const [fixed, setFixed] = useState<Set<string>>(new Set());
  const of = (t: string) => (sessions.data || []).filter((s) => s.type === t).map((s) => ({ value: s.id, label: `${s.id} · ${when(s.started_at)}` }));
  const run = useMutation({ mutationFn: ({ path, body }: { path: string; body: any }) => post<Job>(path, body), onSuccess: (j) => setJob(j.job_id) });
  const stable = (ov.data?.cameras || []).filter((c) => c.movement?.status === "stable").map((c) => c.id);
  const allCams = (ov.data?.cameras || []).map((c) => c.id);
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <Card title="Intrinsics (FR-12)">
        <div className="flex flex-wrap items-center gap-2">
          <Select value={intr} onChange={setIntr} placeholder="Intrinsic session" options={of("intrinsic")} />
          <Select value={model} onChange={(v) => setModel(v)} options={[{ value: "opencv5", label: "OpenCV 5-coef" }, { value: "rational8", label: "Rational 8-coef" }]} />
          <Button kind="primary" role="operator" disabled={!intr} onClick={() => run.mutate({ path: "/api/calibrate/intrinsic", body: { session_id: intr, model } })}>Calibrate</Button>
        </div>
        <p className="mt-2 text-xs text-ink-faint">Views worse than 3× the median error are dropped and the fit is re-run. Lens and focus must stay fixed afterwards.</p>
      </Card>
      <Card title="Rig extrinsics (FR-14..FR-17)">
        <div className="flex flex-wrap items-center gap-2">
          <Select value={ext} onChange={setExt} placeholder="Extrinsic session" options={of("extrinsic")} />
          <Select value={wr} onChange={setWr} placeholder="World reference session" options={of("world_ref")} />
        </div>
        <label className="mt-3 flex items-center gap-2 text-sm">
          <input type="checkbox" checked={selective} onChange={(e) => { setSelective(e.target.checked); setFixed(new Set(stable)); }} />
          Selective recalibration: hold Stable cameras fixed (spec 9.4)
        </label>
        {selective && (
          <div className="mt-2">
            <div className="mb-1 text-xs text-ink-faint">Held fixed ({fixed.size}); pre-selected from the last check's Stable cameras.</div>
            <div className="flex flex-wrap gap-1.5">
              {allCams.map((c) => (
                <button key={c} onClick={() => setFixed((f) => { const n = new Set(f); n.has(c) ? n.delete(c) : n.add(c); return n; })}
                        className={`rounded border px-2 py-0.5 text-xs ${fixed.has(c) ? "border-good/60 bg-good/10" : "border-critical/50 text-critical"}`}>
                  {c} {fixed.has(c) ? "fixed" : "free"}
                </button>
              ))}
            </div>
          </div>
        )}
        <div className="mt-3">
          <Button kind="primary" role="operator" disabled={!ext || (!wr && !selective)}
                  onClick={() => run.mutate({ path: "/api/calibrate/extrinsic", body: { session_id: ext, world_ref_session_id: wr || null, fixed_camera_ids: selective ? [...fixed] : null } })}>
            Run calibration
          </Button>
        </div>
      </Card>
      <div className="lg:col-span-2 space-y-2">
        <ErrorBox error={run.error} />
        <JobPanel jobId={job} onDone={() => qc.invalidateQueries({ queryKey: ["profiles"] })} />
      </div>
    </div>
  );
}

function ProfileDetail({ id }: { id: number }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["profile", id], queryFn: () => api<Profile>(`/api/profiles/${id}`) });
  const [reason, setReason] = useState("");
  const done = () => { qc.invalidateQueries({ queryKey: ["profiles"] }); qc.invalidateQueries({ queryKey: ["profile", id] }); qc.invalidateQueries({ queryKey: ["overview"] }); };
  const approve = useMutation({ mutationFn: () => post(`/api/profiles/${id}/approve`), onSuccess: done });
  const reject = useMutation({ mutationFn: () => post(`/api/profiles/${id}/reject`, { reason }), onSuccess: done });
  const p = q.data;
  if (!p) return <div className="text-sm text-ink-muted">Loading…</div>;
  const graph = p.extra?.graph;
  const worst = Math.max(0, ...p.document.cameras.map((c) => c.rms_px || 0));
  return (
    <Card title={<>{p.kind === "rig" ? "Rig" : "Intrinsic"} profile {ver(p.rig_version)} <ProfileStatus s={p.status} /></>}
          actions={<>
            <a className="text-sm text-accent hover:underline" href={`/api/reports/${p.id}.pdf`}>PDF report</a>
            <a className="text-sm text-accent hover:underline" href={`/api/profiles/${p.id}/export?format=json`}>JSON</a>
          </>}>
      <div className="mb-3 grid grid-cols-2 gap-2 text-sm md:grid-cols-5">
        <div><div className="text-xs text-ink-faint">Mean reprojection</div>{fmt(p.mean_reproj_px, 3, " px")}</div>
        <div><div className="text-xs text-ink-faint">p95</div>{fmt(p.p95_reproj_px, 3, " px")}</div>
        <div><div className="text-xs text-ink-faint">Scale check</div>{fmt(p.scale_error_mm, 2, " mm")}</div>
        <div><div className="text-xs text-ink-faint">Worst camera</div><span className={worst > 1 ? "text-critical" : ""}>{fmt(worst, 3, " px")}</span></div>
        <div><div className="text-xs text-ink-faint">Created</div>{p.created_by} · {when(p.created_at)}</div>
      </div>
      {p.status === "draft" && (
        <div className="mb-3 flex flex-wrap items-center gap-2 rounded border border-line bg-surface-2 p-2">
          <Button kind="primary" role="approver" onClick={() => approve.mutate()} disabled={approve.isPending}>Approve as baseline</Button>
          <input className={`${inputCls} flex-1`} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Reason for rejecting" />
          <Button kind="danger" role="approver" disabled={!reason} onClick={() => reject.mutate()}>Reject</Button>
          <span className="w-full text-xs text-ink-faint">Approval writes read-only files and makes this the baseline; the previous baseline is kept as superseded.</span>
        </div>
      )}
      <ErrorBox error={approve.error || reject.error} />
      {p.rejected_reason && <div className="mb-2 text-sm text-critical">Rejected: {p.rejected_reason}</div>}
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead><tr>{["Camera", "fx / fy", "cx / cy", "RMS px", "p95 px", "Obs.", "Centre (m)", "Intrinsics from"].map((h) => <th key={h} className={th}>{h}</th>)}</tr></thead>
          <tbody>
            {p.document.cameras.map((c) => (
              <tr key={c.camera_id} className="border-t border-line">
                <td className={`${td} font-semibold`}>{c.camera_id}</td>
                <td className={td}>{fmt(c.K[0][0], 1)} / {fmt(c.K[1][1], 1)}</td>
                <td className={td}>{fmt(c.K[0][2], 1)} / {fmt(c.K[1][2], 1)}</td>
                <td className={`${td} ${(c.rms_px || 0) > 1 ? "text-critical" : (c.rms_px || 0) > 0.5 ? "text-warning" : ""}`}>{fmt(c.rms_px, 3)}</td>
                <td className={td}>{fmt(c.p95_px, 3)}</td>
                <td className={td}>{c.n_obs ?? "—"}</td>
                <td className={`${td} font-mono text-xs`}>{c.center_m ? c.center_m.map((v) => v.toFixed(3)).join(", ") : "—"}</td>
                <td className={td}>{c.intrinsics_source_profile ? ver(c.intrinsics_source_profile) : "this"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {graph && (
        <details className="mt-3">
          <summary className="cursor-pointer text-sm text-ink-muted">Camera graph: reference {graph.reference}, {graph.edges?.length} links, {graph.components?.length} component(s)</summary>
          <div className="mt-2 flex flex-wrap gap-1.5 text-xs">
            {(graph.edges || []).sort((a: any, b: any) => b.shared_frames - a.shared_frames).map((e: any) => (
              <span key={`${e.a}-${e.b}`} className="rounded border border-line px-1.5 py-0.5">{e.a}–{e.b} <span className="text-ink-faint">{e.shared_frames} frames</span></span>
            ))}
          </div>
        </details>
      )}
    </Card>
  );
}

export default function CalibrationPage() {
  const q = useQuery({ queryKey: ["profiles"], queryFn: () => api<ProfileSummary[]>("/api/profiles") });
  const [open, setOpen] = useState<number | null>(null);
  const cur = open ?? q.data?.[0]?.id ?? null;
  return (
    <div className="space-y-4">
      <PageTitle title="Calibration" sub="Run calibrations, review drafts, approve a baseline (FR-12..FR-20)" />
      <RunPanel />
      <ErrorBox error={q.error} />
      <div className="grid gap-4 xl:grid-cols-[340px_1fr]">
        <Card title="Profiles">
          {q.data?.length === 0 && <Empty>No profiles yet.</Empty>}
          <ul className="space-y-1">
            {(q.data || []).map((p) => (
              <li key={p.id}>
                <button onClick={() => setOpen(p.id)} className={`w-full rounded px-2 py-1.5 text-left text-sm hover:bg-surface-2 ${cur === p.id ? "bg-surface-3" : ""}`}>
                  <div className="flex items-center justify-between"><span>{p.kind} {ver(p.rig_version)}</span><ProfileStatus s={p.status} /></div>
                  <div className="text-xs text-ink-faint">{when(p.created_at)} · {fmt(p.mean_reproj_px, 3, " px")} · {p.camera_ids.length} cams</div>
                </button>
              </li>
            ))}
          </ul>
        </Card>
        {cur ? <ProfileDetail key={cur} id={cur} /> : <Empty>Choose a profile.</Empty>}
      </div>
    </div>
  );
}
