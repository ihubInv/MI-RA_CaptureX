import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, post } from "../api/client";
import type { Job, TakeBrief, TakeRemote } from "../api/types";
import { Button, ErrorBox, fmt, inputCls, when } from "./ui";

const LINK_MBPS = 105; // measured on the rig: the PC's gigabit port, shared by all cameras

const mb = (b: number) => (b >= 1e9 ? `${fmt(b / 1e9, 1)} GB` : `${fmt(b / 1e6, 0)} MB`);
const eta = (b: number) => {
  const s = b / (LINK_MBPS * 1e6);
  return s < 60 ? `~${Math.max(1, Math.round(s))} s` : `~${fmt(s / 60, 1)} min`;
};

/** Download a take straight from the cameras' drives over the network, then match its frames. */
export default function TakeFetch({ sid, sessionCameras, onJob }: { sid: string; sessionCameras: string[]; onJob: (id: string) => void }) {
  const takes = useQuery({ queryKey: ["takes"], queryFn: () => api<TakeBrief[]>("/api/takes"), refetchInterval: 15000 });
  const [every, setEvery] = useState(10);
  const fetchTake = useMutation({
    mutationFn: ({ take_id, kind }: { take_id: string; kind: "proxy" | "braw" }) =>
      post<Job>(`/api/sessions/${sid}/fetch-take`, { take_id, kind, every }),
    onSuccess: (j) => onJob(j.job_id),
  });
  const list = (takes.data || []).slice(0, 8);
  return (
    <div>
      <p className="mb-2 text-xs text-ink-faint">
        No need to take the SSDs out: CaptureX reads each camera's drive over the network. <b>Proxies</b> (H.264 1080p, written next to every BRAW)
        come in seconds and are matched right away; <b>BRAW</b> (6K originals) is saved for DaVinci Resolve. Fetch only after Stop.
      </p>
      <ErrorBox error={takes.error} />
      {takes.isSuccess && list.length === 0 && <div className="text-xs text-ink-muted">No take yet: record with the Record button on the Cameras page.</div>}
      <div className="space-y-2">
        {list.map((t) => (
          <FetchRow key={t.take_id} t={t} sessionCameras={sessionCameras} busy={fetchTake.isPending}
            onFetch={(kind) => fetchTake.mutate({ take_id: t.take_id, kind })} />
        ))}
      </div>
      {list.length > 0 && (
        <div className="mt-2 flex items-center gap-2 text-xs text-ink-muted">
          extract every <input type="number" min={1} className={`${inputCls} w-16 py-0.5`} value={every} onChange={(e) => setEvery(Math.max(1, +e.target.value))} /> frames after the proxies arrive
        </div>
      )}
      <ErrorBox error={fetchTake.error} />
    </div>
  );
}

function FetchRow({ t, sessionCameras, busy, onFetch }: {
  t: TakeBrief; sessionCameras: string[]; busy: boolean; onFetch: (kind: "proxy" | "braw") => void;
}) {
  const [check, setCheck] = useState(false);
  const remote = useQuery({ queryKey: ["take-remote", t.take_id], queryFn: () => api<TakeRemote>(`/api/takes/${t.take_id}/remote`), enabled: check });
  const recording = t.stopped_at === null;
  const inSession = t.camera_ids.filter((c) => sessionCameras.includes(c)).length;
  const unc = Math.max(t.clock_summary?.max_uncertainty_ms ?? 0, t.clock_summary_stop?.max_uncertainty_ms ?? 0);
  const r = remote.data;
  return (
    <div className="rounded border border-line px-2 py-1.5">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-mono text-xs">{t.take_id}</span>
        <span className="text-xs text-ink-faint">{when(t.started_at)}</span>
        <span className="text-xs text-ink-faint">{t.camera_ids.length} cameras{inSession < t.camera_ids.length && ` (${inSession} in this session)`}</span>
        {recording ? <span className="text-xs text-critical">● recording</span>
          : t.clock_summary && <span className={`text-xs ${unc <= 8 ? "text-good" : "text-warning"}`} title="clock measurement at Record / Stop">clocks ±{fmt(unc, 1)} ms</span>}
        <span className="ml-auto flex gap-1.5">
          <Button kind="ghost" onClick={() => (check ? remote.refetch() : setCheck(true))}>{remote.isFetching ? "Checking…" : "Check cameras"}</Button>
          <Button role="operator" kind="primary" disabled={busy || recording || inSession === 0} onClick={() => onFetch("proxy")}
            title="download the proxies of this take and extract matched frames">Fetch proxies & match</Button>
          <Button role="operator" disabled={busy || recording || inSession === 0} onClick={() => onFetch("braw")}
            title="download the 6K BRAW originals for DaVinci Resolve">Download BRAW</Button>
        </span>
      </div>
      <ErrorBox error={remote.error} />
      {r && (
        <div className="mt-1.5 text-xs text-ink-muted">
          proxies on {r.count.proxy}/{t.camera_ids.length} cameras · {mb(r.bytes.proxy)} ({eta(r.bytes.proxy)}) ·
          BRAW on {r.count.braw}/{t.camera_ids.length} · {mb(r.bytes.braw)} ({eta(r.bytes.braw)})
          {Object.entries(r.cameras).filter(([, v]) => !v.proxy || !v.braw).length > 0 && (
            <div className="mt-1 flex flex-wrap gap-1">
              {Object.entries(r.cameras).sort().filter(([, v]) => !v.proxy || !v.braw).map(([c, v]) => (
                <span key={c} className="rounded border border-warning/50 px-1.5 py-0.5 text-warning" title={v.error || ""}>
                  {c}: {v.error ? "unreachable" : !v.braw && !v.proxy ? "clip not on drive" : !v.proxy ? "no proxy" : "no BRAW"}
                </span>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
