import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, post } from "../api/client";
import type { Alert, Job, Session, Verification } from "../api/types";
import { ACTION_TEXT, Button, Card, Empty, ErrorBox, fmt, JobPanel, MoveChip, PageTitle, Select, td, th, when } from "../components/ui";

const RIG_TEXT: Record<string, string> = {
  none: "All cameras within tolerance. No action.",
  selective_extrinsic_recalibration: "Some cameras moved: recalibrate them with the Stable cameras held fixed.",
  full_extrinsic_recalibration: "Many cameras moved: run a full extrinsic calibration.",
  intrinsic_check: "Optics changed on some cameras: restore lens settings or recalibrate intrinsics.",
  replace_target_and_recheck: "A verification target is out of place: re-place it and run again.",
  network_check: "Cameras could not be verified: check network and power, then re-run.",
};

function Result({ v }: { v: Verification }) {
  const s = v.summary || {};
  return (
    <Card title={<>Check #{v.id} · {when(v.ts)} {v.is_reference && <span className="ml-1 rounded border border-accent/60 px-1.5 text-[11px] text-accent">reference</span>}</>}
          actions={<span className="text-xs text-ink-faint">baseline v{v.baseline_version} · {v.created_by}</span>}>
      <div className={`mb-3 rounded border px-3 py-2 text-sm ${s.rig_action === "none" ? "border-good/50 bg-good/10" : "border-warning/50 bg-warning/10"}`}>
        <span className="font-medium">{s.rig_action === "none" ? "✓ " : "◐ "}{RIG_TEXT[s.rig_action || ""] || s.rig_action}</span>
        {s.rig_message && <div className="mt-0.5 text-ink-muted">{s.rig_message}</div>}
      </div>
      {v.target_misplaced && s.targets && (
        <div className="mb-3 text-sm">
          {Object.entries(s.targets).filter(([, t]: any) => t.misplaced).map(([k, t]: any) => (
            <div key={k} className="text-warning">◐ Target {k} shifted {fmt(t.shift_mm, 1)} mm / {fmt(t.shift_deg, 2)}° — agreed by {t.inliers?.length ?? "most"} of {t.seen_by?.length ?? "?"} cameras; excluded from this check.</div>
          ))}
        </div>
      )}
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead><tr>{["Camera", "Status", "Δ position", "Δ rotation", "Δ reproj.", "Action", "Why"].map((h) => <th key={h} className={th}>{h}</th>)}</tr></thead>
          <tbody>
            {(v.results || []).map((r) => (
              <tr key={r.camera_id} className="border-t border-line">
                <td className={`${td} font-semibold`}>{r.camera_id}</td>
                <td className={td}><MoveChip status={r.status} small /></td>
                <td className={`${td} tabular-nums`}>{fmt(r.d_trans_mm, 2, " mm")}</td>
                <td className={`${td} tabular-nums`}>{fmt(r.d_rot_deg, 3, "°")}</td>
                <td className={`${td} tabular-nums`}>{fmt(r.d_reproj_px, 2, " px")}</td>
                <td className={td}>{ACTION_TEXT[r.action] || r.action}</td>
                <td className={`${td} text-xs text-ink-muted`}>{r.reasons.join("; ")}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function Tune({ checks }: { checks: Verification[] }) {
  const [sel, setSel] = useState<Set<number>>(new Set());
  const m = useMutation({ mutationFn: () => post<any>("/api/thresholds/tune", { verification_ids: [...sel] }) });
  return (
    <Card title="Tune thresholds (spec 9.2)">
      <p className="mb-2 text-xs text-ink-faint">Pick 3–5 back-to-back checks taken with nothing moved. Each camera's Stable threshold becomes max(default, 3σ).</p>
      <div className="mb-2 flex flex-wrap gap-1.5">
        {checks.slice(0, 20).map((v) => (
          <button key={v.id} onClick={() => setSel((s) => { const n = new Set(s); n.has(v.id) ? n.delete(v.id) : n.add(v.id); return n; })}
                  className={`rounded border px-2 py-0.5 text-xs ${sel.has(v.id) ? "border-accent bg-accent/20" : "border-line-strong"}`}>#{v.id}</button>
        ))}
      </div>
      <Button role="approver" disabled={sel.size < 3} onClick={() => m.mutate()}>Suggest thresholds</Button>
      <div className="mt-2"><ErrorBox error={m.error} /></div>
      {m.data && (
        <>
          <table className="mt-2 w-full text-xs">
            <thead><tr>{["Camera", "max Δ mm", "max Δ °", "Stable mm", "Stable °"].map((h) => <th key={h} className={th}>{h}</th>)}</tr></thead>
            <tbody>
              {Object.entries(m.data.cameras).map(([c, d]: any) => (
                <tr key={c} className="border-t border-line">
                  <td className={td}>{c}</td><td className={td}>{d.max_mm}</td><td className={td}>{d.max_deg}</td>
                  <td className={`${td} ${d.changed ? "text-warning" : ""}`}>{d.current.stable_mm} → {d.suggested.stable_mm}</td>
                  <td className={`${td} ${d.changed ? "text-warning" : ""}`}>{d.current.stable_deg} → {d.suggested.stable_deg}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="mt-2 text-xs text-ink-faint">To apply, an admin copies this into config/settings.yaml → monitoring.per_camera_thresholds:</p>
          <pre className="mt-1 max-h-40 overflow-auto rounded bg-surface-2 p-2 text-xs">{JSON.stringify(m.data.per_camera_thresholds, null, 1) || "{}"}</pre>
        </>
      )}
    </Card>
  );
}

export default function MonitoringPage() {
  const qc = useQueryClient();
  const sessions = useQuery({ queryKey: ["sessions", "verification"], queryFn: () => api<Session[]>("/api/sessions?type=verification") });
  const checks = useQuery({ queryKey: ["verifications"], queryFn: () => api<Verification[]>("/api/verifications?limit=100") });
  const alerts = useQuery({ queryKey: ["alerts", "all"], queryFn: () => api<Alert[]>("/api/alerts?open_only=false&limit=200") });
  const [sid, setSid] = useState("");
  const [job, setJob] = useState<string | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const run = useMutation({ mutationFn: () => post<Job>("/api/verify", { session_id: sid }), onSuccess: (j) => setJob(j.job_id) });
  const ack = useMutation({ mutationFn: (id: number) => post(`/api/alerts/${id}/ack`), onSuccess: () => qc.invalidateQueries({ queryKey: ["alerts"] }) });
  const list = checks.data || [];
  const cur = list.find((v) => v.id === open) || list[0];
  return (
    <div className="space-y-4">
      <PageTitle title="Monitoring" sub="Movement checks against the approved baseline (FR-21..FR-27)" />
      <Card title="Run a movement check">
        <div className="flex flex-wrap items-center gap-2">
          <Select value={sid} onChange={setSid} placeholder="Verification session (frames detected)" options={(sessions.data || []).map((s) => ({ value: s.id, label: `${s.id} · ${when(s.started_at)}` }))} />
          <Button kind="primary" role="operator" disabled={!sid || run.isPending} onClick={() => run.mutate()}>Verify</Button>
          <span className="text-xs text-ink-faint">Create the session in Sessions, import 5 s of footage, extract and detect first.</span>
        </div>
        <div className="mt-2 space-y-2">
          <ErrorBox error={run.error} />
          <JobPanel jobId={job} onDone={(j) => { setOpen(j.result?.verification_id ?? null); qc.invalidateQueries({ queryKey: ["verifications"] }); qc.invalidateQueries({ queryKey: ["overview"] }); }} />
        </div>
      </Card>
      <div className="grid gap-4 xl:grid-cols-[300px_1fr]">
        <Card title="History">
          {list.length === 0 && <Empty>No checks yet.</Empty>}
          <ul className="max-h-[60vh] space-y-1 overflow-auto">
            {list.map((v) => {
              const c = v.summary?.counts || {};
              return (
                <li key={v.id}>
                  <button onClick={() => setOpen(v.id)} className={`w-full rounded px-2 py-1.5 text-left text-sm hover:bg-surface-2 ${cur?.id === v.id ? "bg-surface-3" : ""}`}>
                    <div className="flex justify-between"><span>#{v.id}</span><span className="text-xs text-ink-faint">{when(v.ts)}</span></div>
                    <div className="text-xs text-ink-muted">
                      {c.moved ? <span className="text-critical">✕ {c.moved} moved </span> : null}
                      {c.watch ? <span className="text-warning">◐ {c.watch} watch </span> : null}
                      {c.stable || 0} stable{v.target_misplaced ? " · target misplaced" : ""}
                    </div>
                  </button>
                </li>
              );
            })}
          </ul>
        </Card>
        {cur ? <Result v={cur} /> : <Empty>No result to show.</Empty>}
      </div>
      <div className="grid gap-4 xl:grid-cols-2">
        <Card title="Alerts">
          {(alerts.data || []).length === 0 && <Empty>No alerts.</Empty>}
          <ul className="max-h-[50vh] divide-y divide-line overflow-auto text-sm">
            {(alerts.data || []).map((a) => (
              <li key={a.id} className={`flex items-start justify-between gap-3 py-2 ${a.acknowledged_at ? "opacity-50" : ""}`}>
                <div>
                  <span className={a.severity === "high" ? "text-critical" : a.severity === "medium" ? "text-warning" : "text-ink-muted"}>
                    {a.severity === "high" ? "✕" : "◐"} {a.severity}
                  </span>{" "}
                  <span className="font-semibold">{a.camera_id || "rig"}</span> {a.text}
                  <div className="text-xs text-ink-faint">{when(a.ts)} · {a.source}{a.acknowledged_by ? ` · acknowledged by ${a.acknowledged_by}` : ""}</div>
                </div>
                {!a.acknowledged_at && <Button role="operator" onClick={() => ack.mutate(a.id)}>Acknowledge</Button>}
              </li>
            ))}
          </ul>
        </Card>
        <Tune checks={list} />
      </div>
    </div>
  );
}
