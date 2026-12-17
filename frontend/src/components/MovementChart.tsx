// Movement history for one camera: Δ position (mm) per check, with the camera's
// Stable / Moved thresholds as labelled reference lines. One series, so no legend;
// each point's status is in the tooltip and the table below (never colour alone).
import { useState } from "react";
import type { MoveStatus } from "../api/types";
import { MOVE_META, fmt, parseTs, when } from "./ui";

export interface MovePoint {
  ts: string;
  d_trans_mm: number | null;
  d_rot_deg: number | null;
  status: MoveStatus;
  verification_id: number;
}

const W = 640, H = 210, L = 44, R = 78, T = 24, B = 26;

const tickLabel = (t: number, span: number) =>
  span < 86_400_000 ? new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : new Date(t).toLocaleDateString();

export default function MovementChart({ points, stableMm, movedMm }: { points: MovePoint[]; stableMm: number; movedMm: number }) {
  const [hover, setHover] = useState<number | null>(null);
  const pts = points.filter((p) => p.d_trans_mm !== null).sort((a, b) => +parseTs(a.ts) - +parseTs(b.ts));
  if (pts.length === 0) return <div className="text-sm text-ink-muted">No movement checks yet.</div>;
  const t0 = +parseTs(pts[0].ts), t1 = +parseTs(pts[pts.length - 1].ts);
  const ymax = Math.max(movedMm * 1.25, ...pts.map((p) => p.d_trans_mm as number)) * 1.05;
  const x = (t: number) => (t1 === t0 ? L + (W - L - R) / 2 : L + ((t - t0) / (t1 - t0)) * (W - L - R));
  const y = (v: number) => T + (1 - v / ymax) * (H - T - B);
  const ticks = [0, 1, 2, 3, 4].map((i) => (ymax * i) / 4);
  const path = pts.map((p, i) => `${i ? "L" : "M"}${x(+parseTs(p.ts)).toFixed(1)},${y(p.d_trans_mm as number).toFixed(1)}`).join(" ");
  const hp = hover !== null ? pts[hover] : null;
  return (
    <div className="relative">
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full" role="img" aria-label="Camera position change per verification check, millimetres">
        {ticks.map((v) => (
          <g key={v}>
            <line x1={L} x2={W - R} y1={y(v)} y2={y(v)} stroke="#303030" strokeWidth={1} />
            <text x={L - 6} y={y(v) + 3} textAnchor="end" fontSize={10} fill="#a3a3a3">{v.toFixed(1)}</text>
          </g>
        ))}
        <line x1={L} x2={W - R} y1={y(0)} y2={y(0)} stroke="#474747" strokeWidth={1} />
        <text x={L} y={11} fontSize={10} fill="#a3a3a3" textAnchor="end">Δ mm</text>
        {[[stableMm, "Stable ≤"], [movedMm, "Moved ≥"]].map(([v, lab]) => (
          <g key={String(lab)}>
            <line x1={L} x2={W - R} y1={y(v as number)} y2={y(v as number)} stroke="#737373" strokeDasharray="4 4" strokeWidth={1} />
            <text x={W - R + 6} y={y(v as number) + 3} fontSize={10} fill="#ececec">{`${lab} ${v} mm`}</text>
          </g>
        ))}
        <path d={path} fill="none" stroke="#4f8ff7" strokeWidth={2} strokeLinejoin="round" />
        {pts.map((p, i) => (
          <g key={p.verification_id} onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)}>
            <circle cx={x(+parseTs(p.ts))} cy={y(p.d_trans_mm as number)} r={12} fill="transparent" />
            <circle cx={x(+parseTs(p.ts))} cy={y(p.d_trans_mm as number)} r={hover === i ? 5.5 : 4}
                    fill={MOVE_META[p.status].hex} stroke="#191919" strokeWidth={2} />
          </g>
        ))}
        <text x={L} y={H - 6} fontSize={10} fill="#a3a3a3">{tickLabel(t0, t1 - t0)}</text>
        <text x={W - R} y={H - 6} fontSize={10} fill="#a3a3a3" textAnchor="end">{tickLabel(t1, t1 - t0)}</text>
      </svg>
      {hp && (
        <div className="pointer-events-none absolute right-2 top-2 rounded border border-line-strong bg-surface-2 px-2 py-1 text-xs shadow">
          <div className="text-ink-muted">{when(hp.ts)} · check #{hp.verification_id}</div>
          <div>{fmt(hp.d_trans_mm, 2)} mm · {fmt(hp.d_rot_deg, 3)}°</div>
          <div>{MOVE_META[hp.status].icon} {MOVE_META[hp.status].label}</div>
        </div>
      )}
    </div>
  );
}
