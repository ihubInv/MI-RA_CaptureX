// Frame-level matching view: session frame N on every camera, side by side, with detected corners.
import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { Alignment, CaptureLogEntry, FrameIndex } from "../api/types";
import { Card, Empty, ErrorBox, fmt } from "./ui";

export default function FrameMatch({ sid, alignment }: { sid: string; alignment?: Partial<Alignment> & { stream_offsets_ms?: Record<string, number> } }) {
  const idx = useQuery({ queryKey: ["frames", sid], queryFn: () => api<FrameIndex>(`/api/sessions/${sid}/frames`), refetchInterval: 5000 });
  const log = useQuery({ queryKey: ["capture-log", sid], queryFn: () => api<CaptureLogEntry[]>(`/api/live/capture/log/${sid}`), refetchInterval: 5000 });
  const frames = idx.data ? (idx.data.common.length ? idx.data.common : idx.data.all) : [];
  const [pos, setPos] = useState(0);
  const [cols, setCols] = useState(4);
  useEffect(() => { if (frames.length && pos >= frames.length) setPos(frames.length - 1); }, [frames.length, pos]);
  const n = frames[pos];
  const entry = useMemo(() => (log.data || []).find((e) => e.frame === n), [log.data, n]);

  if (idx.error) return <ErrorBox error={idx.error} />;
  if (!idx.data) return null;
  const d = idx.data;
  return (
    <Card
      title={`Frame match · session frame ${n ?? "—"}`}
      actions={
        <span className="flex items-center gap-2 text-xs">
          {[2, 3, 4, 6].map((c) => (
            <button key={c} onClick={() => setCols(c)} className={`rounded px-1.5 py-0.5 ${cols === c ? "bg-accent text-white" : "bg-surface-2"}`}>{c}</button>
          ))}
        </span>
      }
    >
      {!frames.length ? (
        <Empty>No frames yet: extract frames from clips, or capture from the Live page.</Empty>
      ) : (
        <>
          <div className="mb-3 flex items-center gap-3 text-sm">
            <button className="rounded bg-surface-2 px-2" onClick={() => setPos((p) => Math.max(0, p - 1))}>◀</button>
            <input type="range" min={0} max={frames.length - 1} value={pos} onChange={(e) => setPos(+e.target.value)} className="flex-1" />
            <button className="rounded bg-surface-2 px-2" onClick={() => setPos((p) => Math.min(frames.length - 1, p + 1))}>▶</button>
            <span className="w-28 text-right text-ink-muted">{pos + 1} / {frames.length}</span>
          </div>
          <p className="mb-2 text-xs text-ink-muted">
            {alignment?.method === "live" || entry
              ? <>Live snapshot{entry ? <> · board seen by {entry.boards}/{Object.keys(entry.cameras).length} cameras · frames matched within {fmt(entry.max_match_ms, 0)} ms{entry.offsets_used ? " (stream delays from flash removed)" : " (still board; stream delays not measured)"}</> : ""}</>
              : alignment?.method ? <>Matched by {alignment.method}{alignment.accuracy ? ` · ${alignment.accuracy}` : ""}</> : "Frames not matched yet"}
            {d.common.length < d.all.length && <> · showing the {d.common.length} frames every camera has (of {d.all.length})</>}
          </p>
          <div className="grid gap-2" style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))` }}>
            {d.cameras.map((c) => {
              const has = d.frames[c]?.includes(n);
              const corners = d.corners[c]?.[String(n)] ?? entry?.cameras[c]?.corners;
              const m = entry?.cameras[c]?.match_ms;
              const off = alignment?.clock?.[c];
              return (
                <div key={c} className="overflow-hidden rounded border border-line bg-surface-2">
                  <div className="flex justify-between gap-1 px-1.5 py-0.5 text-[11px]">
                    <span className="font-semibold">{c}</span>
                    <span className="text-ink-muted">
                      {corners !== undefined ? <span className={corners ? "text-good" : "text-critical"}>{corners ? `${corners} corners` : "no board"}</span> : ""}
                      {m !== undefined && <> · {m >= 0 ? "+" : ""}{fmt(m, 0)} ms</>}
                      {off && <> · {off.residual_ms >= 0 ? "+" : ""}{fmt(off.residual_ms, 1)} ms</>}
                    </span>
                  </div>
                  {has ? (
                    <a href={`/api/sessions/${sid}/frames/${c}/${n}.jpg?w=1920`} target="_blank" rel="noreferrer">
                      <img loading="lazy" src={`/api/sessions/${sid}/frames/${c}/${n}.jpg?w=640`} alt={`${c} frame ${n}`} className="aspect-video w-full bg-black object-contain" />
                    </a>
                  ) : (
                    <div className="flex aspect-video items-center justify-center bg-black text-xs text-ink-faint">no frame {n}</div>
                  )}
                </div>
              );
            })}
          </div>
          <p className="mt-2 text-[11px] text-ink-faint">Orange dots: board corners found by detection. Click a picture for full size.</p>
        </>
      )}
    </Card>
  );
}
