import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { post } from "../api/client";
import type { FolderScan, Job, TakeScan } from "../api/types";
import { Button, ErrorBox, inputCls, when } from "./ui";

const STATE_META = {
  ready: { label: "ready", cls: "border-good/40 text-good", icon: "✓" },
  braw_only: { label: "BRAW only — convert", cls: "border-warning/50 text-warning", icon: "◐" },
  missing: { label: "not found", cls: "border-line text-ink-faint", icon: "—" },
} as const;

/** Find the takes recorded through VRCS in a folder of copied drives or renders, and import one. */
export default function TakeImport({ sid, sessionCameras, onJob }: { sid: string; sessionCameras: string[]; onJob: (id: string) => void }) {
  const [source, setSource] = useState("");
  const [every, setEvery] = useState(10);
  const [open, setOpen] = useState<string | null>(null);
  const scan = useMutation({
    mutationFn: () => post<FolderScan>("/api/takes/scan", { source }),
    onSuccess: (r) => setOpen(r.takes[0]?.take_id ?? null),
  });
  const imp = useMutation({
    mutationFn: (take_id: string) => post<Job>(`/api/sessions/${sid}/import-take`, { source, take_id, every }),
    onSuccess: (j) => onJob(j.job_id),
  });
  const res = scan.data;
  return (
    <div>
      <p className="mb-2 text-xs text-ink-faint">
        Copy the cameras' SSDs (or your Resolve renders) into one folder — any layout. CaptureX finds each take's clip per camera
        by file name or start timecode and matches frames with the clocks it measured at Record/Stop.
      </p>
      <div className="flex gap-2">
        <input className={`${inputCls} flex-1`} value={source} onChange={(e) => setSource(e.target.value)} placeholder="D:\\Footage\\2026-12-17" />
        <Button role="operator" disabled={!source.trim() || scan.isPending} onClick={() => scan.mutate()}>
          {scan.isPending ? "Searching…" : "Find takes"}
        </Button>
      </div>
      <ErrorBox error={scan.error} />
      {res && (
        <div className="mt-3 space-y-2">
          <div className="text-xs text-ink-muted">
            {res.video_files} video files · {res.takes.length} take{res.takes.length === 1 ? "" : "s"} found
            {res.unmatched_count > 0 && <span title={res.unmatched.join("\n")}> · {res.unmatched_count} files not from a CaptureX take</span>}
          </div>
          {res.takes.length === 0 && (
            <div className="rounded border border-line p-2 text-xs text-ink-muted">
              No clip of a take recorded through CaptureX was found here. Only takes started with Record in CaptureX carry the clock measurements.
            </div>
          )}
          {res.takes.map((t) => (
            <TakeRow key={t.take_id} t={t} open={open === t.take_id} onToggle={() => setOpen(open === t.take_id ? null : t.take_id)}
              sessionCameras={sessionCameras} busy={imp.isPending} onImport={() => imp.mutate(t.take_id)} />
          ))}
          {res.takes.length > 0 && (
            <div className="flex items-center gap-2 text-xs text-ink-muted">
              extract every <input type="number" min={1} className={`${inputCls} w-16 py-0.5`} value={every} onChange={(e) => setEvery(Math.max(1, +e.target.value))} /> frames after import
            </div>
          )}
          <ErrorBox error={imp.error} />
        </div>
      )}
    </div>
  );
}

function TakeRow({ t, open, onToggle, sessionCameras, busy, onImport }: {
  t: TakeScan; open: boolean; onToggle: () => void; sessionCameras: string[]; busy: boolean; onImport: () => void;
}) {
  const inSession = Object.entries(t.cameras).filter(([c, v]) => v.state === "ready" && sessionCameras.includes(c)).length;
  return (
    <div className="rounded border border-line">
      <div className="flex flex-wrap items-center gap-2 px-2 py-1.5 text-sm">
        <button className="font-mono text-xs text-accent underline" onClick={onToggle}>{open ? "▾" : "▸"} {t.take_id}</button>
        <span className="text-xs text-ink-faint">{when(t.started_at)}</span>
        <span className="text-xs text-good">✓ {t.ready}</span>
        {t.braw_only > 0 && <span className="text-xs text-warning">◐ {t.braw_only} BRAW only</span>}
        {t.missing > 0 && <span className="text-xs text-ink-faint">— {t.missing} not found</span>}
        <span className="text-xs text-ink-faint">of {t.camera_count}</span>
        <span className="ml-auto">
          <Button role="operator" kind="primary" disabled={busy || inSession === 0} onClick={onImport}
            title={inSession === 0 ? "no ready clip of a camera in this session" : `import ${inSession} clips and match their frames`}>
            Import & match frames
          </Button>
        </span>
      </div>
      {open && (
        <div className="border-t border-line px-2 py-2">
          <div className="flex flex-wrap gap-1.5 text-xs">
            {Object.entries(t.cameras).sort().map(([c, v]) => {
              const m = STATE_META[v.state];
              const use = v.files.find((f) => f.path === v.use);
              const tip = [v.clip_name && `clip: ${v.clip_name}`, v.start_timecode && `start ${v.start_timecode}`,
                use ? `use: ${use.path} (by ${use.matched_by})` : null, ...v.files.filter((f) => f !== use).map((f) => `also: ${f.path}`)]
                .filter(Boolean).join("\n");
              return (
                <span key={c} className={`rounded border px-1.5 py-0.5 ${m.cls} ${sessionCameras.includes(c) ? "" : "opacity-50"}`} title={tip}>
                  {m.icon} {c} <span className="text-ink-faint">· {use ? use.name : m.label}</span>
                </span>
              );
            })}
          </div>
          {t.braw_only > 0 && (
            <p className="mt-2 text-xs text-ink-muted">
              BRAW cannot be decoded here. In DaVinci Resolve: Deliver → <b>Individual clips</b>, format QuickTime / ProRes 422 HQ (or MP4 H.265),
              <b> File name: use source name</b>, render into this folder — then press <i>Find takes</i> again.
            </p>
          )}
        </div>
      )}
    </div>
  );
}
