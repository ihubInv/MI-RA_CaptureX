// Live view of every camera (cameras -> RTMP -> MediaMTX on this PC -> WebRTC in the browser).
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, post } from "../api/client";
import type { LiveCamera, LiveOverview, LiveResult } from "../api/types";
import { Button, ErrorBox, fmt, PageTitle, Select } from "../components/ui";
import LiveCapturePanel from "../components/LiveCapturePanel";

function playerUrl(cfg: LiveOverview["config"], path: string, big: boolean): string {
  const q = big ? "controls=true&muted=true&autoplay=true&playsinline=true" : "controls=false&muted=true&autoplay=true&playsinline=true";
  return `${window.location.protocol}//${window.location.hostname}:${cfg.webrtc_port}/${path}/?${q}`;
}

function stateOf(c: LiveCamera): { label: string; cls: string } {
  if (!c.reachable) return { label: "Offline", cls: "text-critical" };
  if (c.online) return { label: "● Live", cls: "text-good" };
  if (c.status === "Connecting" || c.status === "Streaming") {
    return c.points_at_vrcs ? { label: "Connecting…", cls: "text-warning" } : { label: `Streaming to ${c.platform ?? "?"}`, cls: "text-warning" };
  }
  return { label: "Live view off", cls: "text-ink-faint" };
}

function Tile({ c, cfg, onOpen, onStart, busy }: {
  c: LiveCamera; cfg: LiveOverview["config"]; onOpen: () => void; onStart: () => void; busy: boolean;
}) {
  const s = stateOf(c);
  return (
    <div className="overflow-hidden rounded-lg border border-line bg-surface-1">
      <div className="flex items-center justify-between gap-2 border-b border-line px-2 py-1 text-xs">
        <span className="font-semibold">{c.camera_id}</span>
        <span className="truncate text-ink-faint" title={c.mount_label}>{c.mount_label}</span>
        <span className={`whitespace-nowrap font-medium ${s.cls}`}>{s.label}</span>
      </div>
      <div className="relative aspect-video bg-black">
        {c.online && c.path ? (
          <>
            <iframe title={c.camera_id} src={playerUrl(cfg, c.path, false)} className="pointer-events-none h-full w-full border-0" allow="autoplay" />
            <button className="absolute inset-0 cursor-zoom-in" onClick={onOpen} aria-label={`Enlarge ${c.camera_id}`} />
          </>
        ) : (
          <div className="flex h-full flex-col items-center justify-center gap-2 text-xs text-ink-faint">
            <span>{c.reachable ? (c.status === "Idle" ? "No live view" : s.label) : "Camera not reachable"}</span>
            {c.reachable && c.status === "Idle" && <Button role="operator" disabled={busy} onClick={onStart}>▶ Start</Button>}
          </div>
        )}
      </div>
      {c.unexpected_path && (
        <div className="px-2 py-1 text-[11px] text-warning">Arriving on “{c.path}” (old setting): power-cycle and start again to fix.</div>
      )}
    </div>
  );
}

export default function LivePage() {
  const qc = useQueryClient();
  const [params, setParams] = useSearchParams();
  const [cols, setCols] = useState<number>(() => Number(localStorage.getItem("vrcs.live.cols") || 4));
  const open = params.get("camera");
  const live = useQuery({ queryKey: ["live"], queryFn: () => api<LiveOverview>("/api/live"), refetchInterval: 4000 });
  const [last, setLast] = useState<LiveResult[] | null>(null);
  const act = useMutation({
    mutationFn: ({ what, ids }: { what: "start" | "stop"; ids: string[] }) =>
      post<{ results: LiveResult[] }>(`/api/live/${what}`, { camera_ids: ids }),
    onSuccess: (r) => { setLast(r.results); qc.invalidateQueries({ queryKey: ["live"] }); },
  });
  useEffect(() => localStorage.setItem("vrcs.live.cols", String(cols)), [cols]);
  useEffect(() => {
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setParams({});
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [setParams]);

  const d = live.data;
  const cams = d?.cameras ?? [];
  const reachable = cams.filter((c) => c.reachable);
  const big = cams.find((c) => c.camera_id === open);
  const nLive = cams.filter((c) => c.online).length;
  const problems = (last ?? []).filter((r) => !r.ok);
  const gridCls = { 2: "grid-cols-2", 3: "grid-cols-3", 4: "grid-cols-4" }[cols] ?? "grid-cols-4";

  return (
    <div className="space-y-4">
      <PageTitle
        title="Live view"
        sub={d ? <>{nLive} of {cams.length} cameras live · receiver {d.mediamtx.running ? <span className="text-good">running</span> : <span className="text-critical">not running</span>} · 1080p preview, recording is not affected</> : "…"}
        actions={
          <>
            <Select value={cols} onChange={setCols} options={[{ value: 2, label: "2 per row" }, { value: 3, label: "3 per row" }, { value: 4, label: "4 per row" }]} />
            <Button role="operator" kind="primary" disabled={act.isPending || !reachable.length}
              onClick={() => act.mutate({ what: "start", ids: reachable.filter((c) => !c.online).map((c) => c.camera_id) })}>
              ▶ Start all
            </Button>
            <Button role="operator" disabled={act.isPending || !nLive}
              onClick={() => act.mutate({ what: "stop", ids: cams.filter((c) => c.online || c.status !== "Idle").map((c) => c.camera_id) })}>
              ■ Stop all
            </Button>
          </>
        }
      />
      <ErrorBox error={live.error || act.error} />
      {d && !d.mediamtx.running && (
        <div className="rounded border border-critical/60 bg-critical/10 p-3 text-sm">
          The live-view receiver (MediaMTX) is not running{d.mediamtx.error ? `: ${d.mediamtx.error}` : ""}. Start all starts it,
          or run <code>tools\mediamtx\mediamtx.exe config\mediamtx.yml</code>.
        </div>
      )}
      {act.isPending && <div className="text-sm text-ink-muted">Setting up the cameras… (a few seconds each)</div>}
      {problems.length > 0 && (
        <div className="rounded border border-warning/50 bg-warning/10 p-3 text-sm">
          {problems.map((r) => <div key={r.camera_id}><b>{r.camera_id}</b>: {r.message}</div>)}
          {problems.some((r) => r.refused) && (
            <div className="mt-1 text-ink-muted">
              This camera firmware does not let CaptureX stop a stream remotely. Press the stream button / menu on the camera, or switch it off and on.
            </div>
          )}
        </div>
      )}
      {d && <LiveCapturePanel liveIds={cams.filter((c) => c.online).map((c) => c.camera_id)} />}
      {d && (
        <div className={`grid gap-2 ${gridCls}`}>
          {cams.map((c) => (
            <Tile key={c.camera_id} c={c} cfg={d.config} busy={act.isPending}
              onOpen={() => setParams({ camera: c.camera_id })}
              onStart={() => act.mutate({ what: "start", ids: [c.camera_id] })} />
          ))}
        </div>
      )}
      <p className="text-xs text-ink-faint">
        Each camera sends a 1080p H.264 preview (~{fmt(6, 0)} Mbps) to {d?.config.server_ip ?? "this PC"}:{d?.config.rtmp_port ?? 1935}.
        Stopping a stream over the network is refused by the camera firmware: stop it on the camera or power-cycle it.
      </p>

      {big && d && (
        <div className="fixed inset-0 z-50 flex flex-col bg-black/90 p-4" onClick={() => setParams({})}>
          <div className="mb-2 flex items-center justify-between text-sm" onClick={(e) => e.stopPropagation()}>
            <span className="font-semibold">{big.camera_id} <span className="font-normal text-ink-muted">· {big.mount_label} · {big.ip}</span></span>
            <span className="flex gap-2">
              {cams.map((c) => (
                <button key={c.camera_id} disabled={!c.online}
                  className={`rounded px-1.5 py-0.5 text-xs ${c.camera_id === big.camera_id ? "bg-accent text-white" : c.online ? "bg-surface-2 hover:bg-surface-3" : "opacity-30"}`}
                  onClick={() => setParams({ camera: c.camera_id })}>
                  {c.camera_id.replace("CAM_", "")}
                </button>
              ))}
              <Button kind="ghost" onClick={() => setParams({})}>✕ Close</Button>
            </span>
          </div>
          <div className="flex-1" onClick={(e) => e.stopPropagation()}>
            {big.online && big.path ? (
              <iframe title={`${big.camera_id} large`} src={playerUrl(d.config, big.path, true)} className="h-full w-full border-0" allow="autoplay; fullscreen" allowFullScreen />
            ) : (
              <div className="flex h-full items-center justify-center text-ink-muted">{stateOf(big).label}</div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
