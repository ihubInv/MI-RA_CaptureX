import { Link, useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { CameraCard, Overview } from "../api/types";
import { SYNC_META, useSync } from "../components/SyncPanel";
import { ACTION_TEXT, ago, when, Card, Empty, ErrorBox, fmt, HealthDot, MoveChip, PageTitle, Stat } from "../components/ui";

function CamCard({ c }: { c: CameraCard }) {
  const s = c.status;
  const mv = c.movement;
  const opticsAlert = s?.optics_changed;
  const border =
    mv?.status === "moved" || s?.state === "offline"
      ? "border-critical/70"
      : mv?.status === "watch" || opticsAlert || s?.state === "degraded"
        ? "border-warning/60"
        : "border-line";
  const nav = useNavigate();
  return (
    <div role="link" tabIndex={0} onClick={() => nav(`/cameras?camera=${c.id}`)} onKeyDown={(e) => e.key === "Enter" && nav(`/cameras?camera=${c.id}`)}
         className={`cursor-pointer rounded-lg border bg-surface-1 p-3 hover:bg-surface-2 ${border}`}>
      <div className="flex items-start justify-between gap-2">
        <div>
          <div className="font-semibold">{c.id}</div>
          <div className="text-[11px] text-ink-faint">{c.mount_label || c.ip}</div>
        </div>
        <HealthDot state={s?.state} />
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-1.5">
        <MoveChip status={opticsAlert ? "optics_changed" : mv?.status} small />
        {s?.recording && <span className="rounded bg-critical px-1.5 text-[11px] font-semibold text-white">● REC</span>}
        {s?.reference_locked === false && <span className="rounded border border-warning/50 px-1.5 text-[11px] text-warning">no ref lock</span>}
      </div>
      <dl className="mt-2 grid grid-cols-2 gap-x-2 text-[11px]">
        <dt className="text-ink-faint">Δ pos / rot</dt>
        <dd className="text-right tabular-nums">{mv ? `${fmt(mv.d_trans_mm, 1)} mm · ${fmt(mv.d_rot_deg, 3)}°` : "—"}</dd>
        <dt className="text-ink-faint">Timecode</dt>
        <dd className="text-right font-mono">{s?.timecode || "—"}</dd>
        <dt className="text-ink-faint">Focus / zoom</dt>
        <dd className="text-right tabular-nums">{s ? `${fmt(s.focus, 3)} · ${fmt(s.zoom, 0, " mm")}` : "—"}</dd>
      </dl>
      {mv && mv.action !== "none" && <div className="mt-2 border-t border-line pt-1.5 text-[11px] text-ink-muted">→ {ACTION_TEXT[mv.action] || mv.action}</div>}
      {opticsAlert && <div className="mt-1 text-[11px] text-serious">{s!.optics_reasons.join("; ")}</div>}
    </div>
  );
}

export default function OverviewPage() {
  const sync = useSync();
  const q = useQuery({ queryKey: ["overview"], queryFn: () => api<Overview>("/api/overview"), refetchInterval: 60_000 });
  const ov = q.data;
  if (q.error) return <ErrorBox error={q.error} />;
  if (!ov) return <div className="text-ink-muted">Loading…</div>;
  const online = ov.totals.states.online || 0;
  const lv = ov.last_verification;
  const counts = lv?.summary?.counts || {};
  return (
    <div>
      <PageTitle title="Rig overview" sub="Every camera's health and last movement check (FR-26)" />
      <div className="mb-5 grid grid-cols-2 gap-3 lg:grid-cols-3 2xl:grid-cols-6">
        <Stat label="Cameras online" value={`${online} / ${ov.totals.cameras}`} tone={online < ov.totals.cameras ? "warn" : undefined}
              sub={Object.entries(ov.totals.states).filter(([k]) => k !== "online").map(([k, v]) => `${v} ${k}`).join(", ") || "all reachable"} />
        <Stat label="Frame sync"
              value={sync.data ? <span className="whitespace-nowrap">{SYNC_META[sync.data.state].icon} {{ frame_locked: "Locked", timecode_matched: "TC only", software_sync: "Software", unsynchronised: "Not synced" }[sync.data.state]}</span> : "…"}
              tone={sync.data ? (sync.data.state === "frame_locked" ? undefined : (sync.data.state === "timecode_matched" || sync.data.state === "software_sync") ? "warn" : "bad") : undefined}
              sub={<Link to="/cameras" className="text-accent hover:underline">{sync.data?.summary.find((s) => /not genlocked|own timecode|spread/.test(s)) || "see Cameras"}</Link>} />
        <Stat label="Active profile" value={ov.active_profile ? `v${ov.active_profile.rig_version}` : "none"}
              tone={ov.active_profile ? undefined : "bad"}
              sub={ov.active_profile ? `approved ${ago(ov.active_profile.approved_at)} · ${fmt(ov.active_profile.mean_reproj_px, 3)} px mean` : "calibrate and approve a profile"} />
        <Stat label="Last movement check" value={ov.days_since_check === null ? "never" : ov.days_since_check < 1 ? ago(lv?.ts) : `${fmt(ov.days_since_check, 1)} d ago`}
              tone={ov.check_overdue ? "warn" : undefined}
              sub={ov.check_overdue ? `overdue (every ${ov.overdue_after_days} d)` : lv ? when(lv.ts) : undefined} />
        <Stat label="Last check result" value={lv ? `${counts.moved || 0} moved` : "—"} tone={(counts.moved || 0) > 0 ? "bad" : (counts.watch || 0) > 0 ? "warn" : undefined}
              sub={lv ? `${counts.stable || 0} stable · ${counts.watch || 0} watch · ${counts.not_verified || 0} not verified` : undefined} />
        <Stat label="Open alerts" value={ov.totals.open_alerts} tone={ov.totals.open_alerts ? "warn" : undefined}
              sub={<Link to="/monitoring" className="text-accent hover:underline">see alerts</Link>} />
      </div>
      {lv?.target_misplaced && (
        <div className="mb-4 rounded border border-warning/60 bg-warning/10 px-3 py-2 text-sm">
          ◐ The last check found a verification target out of place; cameras were not judged on it. {lv.summary?.rig_message}
        </div>
      )}
      <Card title="Cameras" actions={<span className="text-xs text-ink-faint">live · updates every poll</span>}>
        {ov.cameras.length === 0 ? (
          <Empty>No cameras in the inventory (config/cameras.yaml).</Empty>
        ) : (
          <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-4">
            {ov.cameras.map((c) => <CamCard key={c.id} c={c} />)}
          </div>
        )}
      </Card>
    </div>
  );
}
