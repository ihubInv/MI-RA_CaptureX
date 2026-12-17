import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, can, post } from "../api/client";
import type { CameraCard, TakeBrief } from "../api/types";
import { ErrorBox, parseTs } from "./ui";

const FLASH_LIMIT_S = 60; // flash matching looks at the first minute of each clip

const clock = (s: number) => {
  const t = Math.max(0, Math.floor(s));
  const h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), sec = t % 60;
  return `${h ? `${h}:` : ""}${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")}`;
};

/** While VRCS is recording a take: a running timer on every page, with Stop. */
export default function RecordingBanner() {
  const qc = useQueryClient();
  const takes = useQuery({ queryKey: ["takes"], queryFn: () => api<TakeBrief[]>("/api/takes"), refetchInterval: 3000 });
  const cams = useQuery({ queryKey: ["cameras"], queryFn: () => api<CameraCard[]>("/api/cameras"), refetchInterval: 15_000 });
  const open = (takes.data || []).find((t) => t.stopped_at === null) || null;
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!open) return;
    const id = window.setInterval(() => setNow(Date.now()), 250);
    return () => window.clearInterval(id);
  }, [open]);
  const stop = useMutation({
    mutationFn: (ids: string[]) => post("/api/cameras/record", { camera_ids: ids, recording: false }),
    onSettled: () => { qc.invalidateQueries({ queryKey: ["takes"] }); qc.invalidateQueries({ queryKey: ["cameras"] }); },
  });
  const rolling = (cams.data || []).filter((c) => c.status?.recording);
  if (!open) {
    // Cameras recording that VRCS did not start (from the camera body): no clock measurements.
    if (!rolling.length) return null;
    return (
      <div className="border-b border-warning/50 bg-warning/10 px-6 py-2 text-sm text-warning">
        ◐ {rolling.length} camera{rolling.length === 1 ? "" : "s"} recording, not started from CaptureX ({rolling.map((c) => c.id).join(", ")}).
        Frames of such clips cannot be matched by the measured clocks.
      </div>
    );
  }
  const elapsed = (now - parseTs(open.started_at).getTime()) / 1000;
  const flashHint = elapsed < 5 ? "wait a few seconds, then flash" : elapsed < FLASH_LIMIT_S ? `flash now if testing (${Math.ceil(FLASH_LIMIT_S - elapsed)} s left)` : "too late for a flash in this take";
  const inTake = rolling.filter((c) => open.camera_ids.includes(c.id)).length;
  return (
    <div className="sticky top-0 z-40 border-b border-critical/60 bg-surface-1/95 px-6 py-2 backdrop-blur" role="status" aria-live="polite">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
        <span className="flex items-center gap-2 font-semibold text-critical">
          <span className="inline-block h-3 w-3 animate-pulse rounded-full bg-critical" aria-hidden /> REC
        </span>
        <span className="font-mono text-3xl tabular-nums leading-none" title="since CaptureX started this take">{clock(elapsed)}</span>
        <span className="text-sm text-ink-muted">
          {open.camera_ids.length} cameras
          {cams.data && <> · {inTake}/{open.camera_ids.length} report recording</>}
          {" "}· {open.fps} fps · <span className="font-mono text-xs">{open.take_id}</span>
        </span>
        <span className={`text-xs ${elapsed < FLASH_LIMIT_S ? "text-ink-faint" : "text-warning"}`}>💡 {flashHint}</span>
        {can("operator") && (
          <button className="ml-auto rounded border border-line-strong bg-surface-2 px-4 py-1.5 text-sm font-medium hover:bg-surface-3 disabled:opacity-50"
            disabled={stop.isPending} onClick={() => stop.mutate(open.camera_ids)}>
            {stop.isPending ? "Stopping…" : `■ Stop all ${open.camera_ids.length}`}
          </button>
        )}
      </div>
      <ErrorBox error={stop.error} />
    </div>
  );
}
