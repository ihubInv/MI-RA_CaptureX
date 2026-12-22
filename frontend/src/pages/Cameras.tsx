import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, post } from "../api/client";
import type { CameraCard, MoveStatus, SyncReport, TakeBrief } from "../api/types";
import StopCheck from "../components/StopCheck";
import SyncPanel, { SYNC_META } from "../components/SyncPanel";
import MovementChart from "../components/MovementChart";
import { ver, ACTION_TEXT, Button, Card, ErrorBox, fmt, HealthDot, MoveChip, PageTitle, td, th, when } from "../components/ui";

interface Detail {
  id: string;
  calibrations: { profile_id: number; kind: string; version: string; status: string; created_at: string; rms_px: number | null; n_obs: number | null; center_mm: number[] | null }[];
  movement_history: { verification_id: number; ts: string; status: MoveStatus; action: string; d_trans_mm: number | null; d_rot_deg: number | null; reasons: string[] }[];
}

function CameraDetail({ id }: { id: string }) {
  const d = useQuery({ queryKey: ["camera", id], queryFn: () => api<Detail>(`/api/cameras/${id}`) });
  const cfg = useQuery({ queryKey: ["settings"], queryFn: () => api<any>("/api/settings") });
  const clips = useMutation({ mutationFn: () => api<{ clips: any[] }>(`/api/cameras/${id}/clips`) });
  const mon = cfg.data?.monitoring;
  const thr = { ...(mon?.thresholds || { stable_mm: 1, moved_mm: 3 }), ...((mon?.per_camera_thresholds || {})[id] || {}) };
  if (!d.data) return <div className="text-sm text-ink-muted">Loading {id}…</div>;
  return (
    <div className="grid gap-4 xl:grid-cols-2">
      <Card title={`${id} — position change per check`}>
        <MovementChart points={d.data.movement_history} stableMm={thr.stable_mm} movedMm={thr.moved_mm} />
        <details className="mt-2">
          <summary className="cursor-pointer text-xs text-ink-faint">Table view</summary>
          <table className="mt-1 w-full text-xs">
            <thead><tr><th className={th}>When</th><th className={th}>Δ mm</th><th className={th}>Δ °</th><th className={th}>Status</th><th className={th}>Action</th></tr></thead>
            <tbody>
              {d.data.movement_history.map((r) => (
                <tr key={r.verification_id} className="border-t border-line">
                  <td className={td}>{when(r.ts)}</td><td className={td}>{fmt(r.d_trans_mm)}</td><td className={td}>{fmt(r.d_rot_deg, 3)}</td>
                  <td className={td}><MoveChip status={r.status} small /></td><td className={td}>{ACTION_TEXT[r.action] || r.action}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      </Card>
      <div className="space-y-4">
        <Card title="Calibration history">
          <table className="w-full text-sm">
            <thead><tr><th className={th}>Profile</th><th className={th}>Status</th><th className={th}>RMS px</th><th className={th}>Obs.</th><th className={th}>Centre (mm)</th></tr></thead>
            <tbody>
              {d.data.calibrations.map((c) => (
                <tr key={c.profile_id} className="border-t border-line">
                  <td className={td}>{c.kind} {ver(c.version)}</td><td className={td}>{c.status}</td><td className={td}>{fmt(c.rms_px, 3)}</td><td className={td}>{c.n_obs ?? "—"}</td>
                  <td className={`${td} font-mono text-xs`}>{c.center_mm ? c.center_mm.map((v) => v.toFixed(0)).join(", ") : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
        <Card title="Clips on the camera" actions={<Button role="operator" onClick={() => clips.mutate()}>List clips</Button>}>
          <ErrorBox error={clips.error} />
          {clips.data && (
            <ul className="max-h-48 overflow-auto font-mono text-xs">
              {clips.data.clips.length === 0 && <li className="text-ink-muted">No clips on the active disk.</li>}
              {clips.data.clips.map((c: any, i: number) => <li key={i}>{c.clipUniqueId ?? i} · {c.filePath || c.name || JSON.stringify(c)}</li>)}
            </ul>
          )}
          <p className="mt-2 text-xs text-ink-faint">The camera API lists clips but cannot download them: copy the card and import the folder in Sessions.</p>
        </Card>
      </div>
    </div>
  );
}

// Software sync: the camera clocks VRCS measured around this take (spec 6).
function TakeLine({ t }: { t: TakeBrief }) {
  const c = t.stopped_at ? t.clock_summary_stop ?? t.clock_summary : t.clock_summary;
  if (!c) return null;
  const nClips = Object.keys(t.clips).length;
  return (
    <div className="mt-1 text-ink-muted">
      Take <span className="font-mono">{t.take_id}</span> · clocks measured on {c.measured}/{t.camera_ids.length} cameras
      {c.max_uncertainty_ms !== null && <> to ±{fmt(c.max_uncertainty_ms, 1)} ms</>}
      {t.stopped_at && <> · {nClips} clip{nClips === 1 ? "" : "s"} noted</>}
      {c.failed.length > 0 && <span className="text-critical"> · not measured: {c.failed.join(", ")}</span>}
    </div>
  );
}

/** The last takes with their start/stop check, so a take can be confirmed after Stop (from any page). */
function RecentTakes() {
  const q = useQuery({ queryKey: ["takes"], queryFn: () => api<TakeBrief[]>("/api/takes"), refetchInterval: 10_000 });
  const done = (q.data || []).filter((t) => t.stopped_at).slice(0, 5);
  if (!done.length) return null;
  return (
    <Card title="Recent takes — start/stop check" className="mb-4">
      <div className="divide-y divide-line">
        {done.map((t, i) => (
          <div key={t.take_id} className="py-2.5 first:pt-0 last:pb-0">
            <div className="mb-1 text-xs text-ink-faint">
              <span className="font-mono text-ink-muted">{t.take_id}</span> · {t.camera_ids.length} cameras
              {t.stream?.started?.length ? <> · live stream started on {t.stream.started.join(", ")} before Record</> : null}
            </div>
            <StopCheck take={t} open={i === 0 && !!t.alignment && !t.alignment.ok} />
          </div>
        ))}
      </div>
    </Card>
  );
}

export default function CamerasPage() {
  const qc = useQueryClient();
  const cams = useQuery({ queryKey: ["cameras"], queryFn: () => api<CameraCard[]>("/api/cameras"), refetchInterval: 15_000 });
  const live = useQuery<Record<string, any>>({ queryKey: ["live-status"], queryFn: () => ({}), staleTime: Infinity });
  const [sel, setSel] = useState<Set<string>>(new Set());
  const [params, setParams] = useSearchParams();
  const open = params.get("camera");
  const setOpen = (id: string | null) => setParams(id ? { camera: id } : {}, { replace: true });
  const refresh = useMutation({ mutationFn: () => post("/api/cameras/refresh"), onSuccess: () => qc.invalidateQueries({ queryKey: ["cameras"] }) });
  const [unsynced, setUnsynced] = useState<SyncReport | null>(null);
  const record = useMutation({
    mutationFn: ({ recording, force = false }: { recording: boolean; force?: boolean }) =>
      post<{ results: any[]; spread_ms: number | null; sync: SyncReport | null; take: TakeBrief | null }>("/api/cameras/record", { camera_ids: [...sel], recording, force }),
    onSuccess: () => { setUnsynced(null); qc.invalidateQueries({ queryKey: ["cameras"] }); qc.invalidateQueries({ queryKey: ["takes"] }); },
    onError: (e) => { if (e instanceof ApiError && e.code === "SYNC_NOT_READY") setUnsynced(e.details.sync as SyncReport); },
  });
  const recordError = record.error instanceof ApiError && record.error.code === "SYNC_NOT_READY" ? null : record.error;
  const streamMixed = record.error instanceof ApiError && record.error.code === "STREAM_STATE_MIXED";
  const list = (cams.data || []).map((c) => ({ ...c, status: live.data?.[c.id] || c.status }));
  const toggle = (id: string) => setSel((s) => { const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n; });
  const all = list.length > 0 && sel.size === list.length;
  return (
    <div>
      <PageTitle
        title="Cameras"
        sub="Status, lens and recording control (FR-01..FR-04)"
        actions={<>
          <Button role="operator" onClick={() => refresh.mutate()} disabled={refresh.isPending}>Poll now</Button>
          <Button role="operator" kind="danger" disabled={!sel.size || record.isPending} onClick={() => record.mutate({ recording: true })}>● Record {sel.size || ""}</Button>
          <Button role="operator" disabled={!sel.size || record.isPending} onClick={() => record.mutate({ recording: false })}>■ Stop {sel.size || ""}</Button>
        </>}
      />
      <ErrorBox error={cams.error || refresh.error || recordError} />
      {streamMixed && (
        <div className="mb-3 mt-2 flex justify-end">
          <Button kind="danger" role="operator" disabled={record.isPending} onClick={() => record.mutate({ recording: true, force: true })}>
            Record anyway (logged)
          </Button>
        </div>
      )}
      <div className="mb-4"><SyncPanel /></div>
      <RecentTakes />
      {unsynced && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60" onClick={() => setUnsynced(null)}>
          <div className="w-[560px] space-y-3 rounded-lg border border-critical/60 bg-surface-1 p-5" onClick={(e) => e.stopPropagation()} role="dialog" aria-modal>
            <h2 className="font-semibold text-critical">✕ Cameras are not frame-synchronised</h2>
            <p className="text-sm text-ink-muted">{SYNC_META[unsynced.state].hint}</p>
            <ul className="list-disc pl-5 text-sm">{unsynced.summary.map((s) => <li key={s}>{s}</li>)}</ul>
            <ul className="max-h-48 overflow-auto text-xs text-ink-muted">
              {unsynced.cameras.filter((c) => !c.ok).map((c) => (
                <li key={c.camera_id}><span className="font-semibold text-ink">{c.camera_id}</span>: {c.issues.filter((i) => i.blocking).map((i) => i.message).join("; ")}</li>
              ))}
            </ul>
            <p className="text-sm">
              You can still record a <b>still-board</b> take. Fire one bright flash that every camera sees right after starting,
              then extract with sync <b>Auto</b> or <b>Flash</b> to match the frames.
            </p>
            <div className="flex justify-end gap-2">
              <Button kind="ghost" onClick={() => setUnsynced(null)}>Cancel</Button>
              <Button kind="danger" role="operator" disabled={record.isPending} onClick={() => record.mutate({ recording: true, force: true })}>Record anyway (logged)</Button>
            </div>
          </div>
        </div>
      )}
      {record.data && (
        <div className="mb-3 rounded border border-line bg-surface-1 px-3 py-2 text-sm">
          {record.data.results.filter((r) => r.ok).length}/{record.data.results.length} cameras answered
          {record.data.spread_ms !== null && <> · start spread {fmt(record.data.spread_ms, 0)} ms</>}
          {record.data.take && <TakeLine t={record.data.take} />}
          {record.data.take?.stream?.started?.length ? (
            <div className="mt-1 text-ink-muted">Live stream started on {record.data.take.stream.started.join(", ")} first, so every camera records the same way.</div>
          ) : null}
          {record.data.take?.stopped_at && <div className="mt-2 border-t border-line pt-2"><StopCheck take={record.data.take} open={!record.data.take.alignment?.ok} /></div>}
          {record.data.results.filter((r) => !r.ok).map((r) => <div key={r.camera_id} className="text-critical">✕ {r.camera_id}: {r.error}</div>)}
        </div>
      )}
      <Card>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className={th}><input type="checkbox" checked={all} onChange={() => setSel(all ? new Set() : new Set(list.map((c) => c.id)))} aria-label="Select all" /></th>
                {["Camera", "Mount", "IP", "Health", "Rec", "Timecode", "Ref lock", "Format", "Focus", "Zoom", "Iris", "Movement", "Latency"].map((h) => <th key={h} className={th}>{h}</th>)}
              </tr>
            </thead>
            <tbody>
              {list.map((c) => {
                const s = c.status;
                return (
                  <tr key={c.id} className={`cursor-pointer border-t border-line hover:bg-surface-2 ${open === c.id ? "bg-surface-2" : ""}`} onClick={() => setOpen(open === c.id ? null : c.id)}>
                    <td className={td} onClick={(e) => e.stopPropagation()}><input type="checkbox" checked={sel.has(c.id)} onChange={() => toggle(c.id)} aria-label={`Select ${c.id}`} /></td>
                    <td className={`${td} whitespace-nowrap font-semibold`}>
                      {c.id}{" "}
                      <Link to={`/live?camera=${c.id}`} onClick={(e) => e.stopPropagation()} title="Live view"
                        className="ml-1 rounded border border-line px-1 text-[10px] font-medium text-accent hover:bg-surface-3">▶ Live</Link>
                    </td>
                    <td className={`${td} text-ink-muted`}>{c.mount_label}</td>
                    <td className={`${td} font-mono text-xs`}>{c.ip}</td>
                    <td className={td}><HealthDot state={s?.state} /></td>
                    <td className={td}>{s?.recording ? <span className="font-semibold text-critical">● REC</span> : "—"}</td>
                    <td className={`${td} font-mono text-xs`}>{s?.timecode || "—"}</td>
                    <td className={td}>{s?.reference_locked === null || s?.reference_locked === undefined ? "—" : s.reference_locked ? "✓ locked" : <span className="text-warning">✕ unlocked</span>}</td>
                    <td className={`${td} text-xs`}>{[s?.resolution && String(s.resolution).replace(",", "×"), s?.frame_rate && `${s.frame_rate} fps`, s?.codec].filter(Boolean).join(" · ") || "—"}</td>
                    <td className={td}>{fmt(s?.focus, 3)}</td>
                    <td className={td}>{fmt(s?.zoom, 0, " mm")}</td>
                    <td className={td}>{s?.iris ? `f/${fmt(s.iris, 1)}` : "—"}</td>
                    <td className={td}><MoveChip status={s?.optics_changed ? "optics_changed" : c.movement?.status} small /></td>
                    <td className={td}>{fmt(s?.latency_ms, 0, " ms")}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Card>
      {open && <div className="mt-4"><CameraDetail id={open} /></div>}
    </div>
  );
}
