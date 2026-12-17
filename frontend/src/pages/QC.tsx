import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, patch } from "../api/client";
import type { QCCamera, QCRow } from "../api/types";
import { Button, Card, Empty, ErrorBox, fmt, PageTitle } from "../components/ui";

/** Corner coverage heat map (FR-13): sequential single hue, light = few corners, dark blue = many. */
function Coverage({ grid }: { grid: number[][] }) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const c = ref.current;
    if (!c || !grid.length) return;
    const h = grid.length, w = grid[0].length;
    c.width = w; c.height = h;
    const ctx = c.getContext("2d")!;
    const max = Math.max(1, ...grid.flat());
    const img = ctx.createImageData(w, h);
    grid.flat().forEach((v, i) => {
      const a = v / max; // #1e1e1e (empty) → #4f8ff7 (dense)
      img.data.set([30 + a * (79 - 30), 30 + a * (143 - 30), 30 + a * (247 - 30), 255], i * 4);
    });
    ctx.putImageData(img, 0, 0);
  }, [grid]);
  const empty = grid.flat().filter((v) => v === 0).length / Math.max(1, grid.flat().length);
  return (
    <div>
      <canvas ref={ref} className="w-full rounded border border-line [image-rendering:pixelated]" aria-label="Detected corner coverage across the image" />
      <div className="mt-1 flex justify-between text-xs text-ink-faint">
        <span>no corners</span><span>{Math.round(empty * 100)}% of cells empty</span><span>most corners</span>
      </div>
      {empty > 0.3 && <div className="mt-1 text-xs text-warning">◐ Image edges are poorly covered: record more frames with the board near the frame edges and corners.</div>}
    </div>
  );
}

export default function QCPage() {
  const { sid = "" } = useParams();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["qc", sid], queryFn: () => api<{ cameras: Record<string, QCCamera> }>(`/api/sessions/${sid}/qc`) });
  const cams = Object.keys(q.data?.cameras || {});
  const [cam, setCam] = useState<string | null>(null);
  const [filter, setFilter] = useState<"all" | "kept" | "rejected">("all");
  const [sel, setSel] = useState<Set<number>>(new Set());
  const c = cam || cams[0];
  const data = c ? q.data?.cameras[c] : undefined;
  const ov = useMutation({
    mutationFn: (decision: "keep" | "reject" | "auto") => patch(`/api/sessions/${sid}/qc`, { camera_id: c, frames: [...sel], decision }),
    onSuccess: () => { setSel(new Set()); qc.invalidateQueries({ queryKey: ["qc", sid] }); qc.invalidateQueries({ queryKey: ["sessions"] }); },
  });
  const rows = (data?.rows || []).filter((r) => filter === "all" || (filter === "kept" ? r.kept : !r.kept));
  const kept = (data?.rows || []).filter((r) => r.kept).length;
  const toggle = (f: number) => setSel((s) => { const n = new Set(s); n.has(f) ? n.delete(f) : n.add(f); return n; });
  return (
    <div>
      <PageTitle title="QC review" sub={<><Link to="/sessions" className="text-accent hover:underline">Sessions</Link> / <span className="font-mono">{sid}</span></>} />
      <ErrorBox error={q.error || ov.error} />
      {q.data && cams.length === 0 && <Empty>No QC yet: run corner detection for this session.</Empty>}
      <div className="mb-3 flex flex-wrap gap-1.5">
        {cams.map((k) => {
          const d = q.data!.cameras[k];
          const n = d.rows.filter((r) => r.kept).length;
          return (
            <button key={k} onClick={() => { setCam(k); setSel(new Set()); }} className={`rounded border px-2 py-1 text-xs ${k === c ? "border-accent bg-accent/20" : "border-line-strong"}`}>
              {k} <span className={n < 15 ? "text-warning" : "text-ink-faint"}>{n}/{d.rows.length}</span>
            </button>
          );
        })}
      </div>
      {data && (
        <div className="grid gap-4 xl:grid-cols-[1fr_320px]">
          <Card
            title={`${c}: ${kept} of ${data.rows.length} frames kept`}
            actions={<>
              {(["all", "kept", "rejected"] as const).map((f) => <Button key={f} kind={filter === f ? "default" : "ghost"} onClick={() => setFilter(f)}>{f}</Button>)}
              <span className="mx-1 h-5 w-px bg-line" />
              <Button role="operator" disabled={!sel.size} onClick={() => ov.mutate("keep")}>Force keep {sel.size || ""}</Button>
              <Button role="operator" kind="danger" disabled={!sel.size} onClick={() => ov.mutate("reject")}>Reject</Button>
              <Button role="operator" kind="ghost" disabled={!sel.size} onClick={() => ov.mutate("auto")}>Reset</Button>
            </>}
          >
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4 2xl:grid-cols-6">
              {rows.map((r: QCRow) => (
                <button key={r.frame} onClick={() => toggle(r.frame)} className={`overflow-hidden rounded border text-left ${sel.has(r.frame) ? "border-accent ring-2 ring-accent" : r.kept ? "border-line" : "border-critical/50"}`}>
                  <img loading="lazy" src={`/api/sessions/${sid}/frames/${c}/${r.frame}.jpg`} alt={`Frame ${r.frame}`} className={`aspect-[3/2] w-full bg-surface-3 object-cover ${r.kept ? "" : "opacity-50"}`} />
                  <div className="px-1.5 py-1 text-[11px]">
                    <div className="flex justify-between">
                      <span className="font-mono">#{r.frame}</span>
                      <span className={r.kept ? "text-good" : "text-critical"}>{r.kept ? "✓ kept" : "✕ rejected"}{r.override ? " (manual)" : ""}</span>
                    </div>
                    <div className="text-ink-faint">{r.n_corners} corners · tilt {fmt(r.tilt_deg, 0, "°")}</div>
                    {r.reasons.length > 0 && <div className="truncate text-ink-muted" title={r.reasons.join("; ")}>{r.reasons.join("; ")}</div>}
                  </div>
                </button>
              ))}
            </div>
          </Card>
          <div className="space-y-4">
            <Card title="Corner coverage">{data.coverage ? <Coverage grid={data.coverage} /> : <div className="text-sm text-ink-muted">No coverage map.</div>}</Card>
            <Card title="Rejection reasons">
              <ul className="space-y-1 text-sm">
                {Object.entries((data.rows || []).flatMap((r) => r.reasons).reduce<Record<string, number>>((a, x) => { const k = x.split(":")[0].trim(); a[k] = (a[k] || 0) + 1; return a; }, {}))
                  .sort((a, b) => b[1] - a[1])
                  .map(([k, n]) => <li key={k} className="flex justify-between"><span className="text-ink-muted">{k}</span><span>{n}</span></li>)}
              </ul>
            </Card>
          </div>
        </div>
      )}
    </div>
  );
}
