// Start/stop check of one take: did every camera start and end its clip within a frame of the others?
import { useState } from "react";
import type { TakeBrief } from "../api/types";
import { fmt, td, th } from "./ui";

const ms = (v: number) => `${v > 0 ? "+" : ""}${fmt(v, 0)} ms`;

export default function StopCheck({ take, open: initiallyOpen = false }: { take: TakeBrief; open?: boolean }) {
  const a = take.alignment;
  const [open, setOpen] = useState(initiallyOpen);
  if (!take.stopped_at) return null;
  if (!a) return <div className="text-xs text-ink-faint">Start/stop check: no clip or clock data for this take.</div>;
  const n = Object.keys(a.cameras).length;
  const bad = [...new Set([...a.bad_start, ...a.bad_end])].sort();
  const frames = Object.values(a.cameras).map((c) => c.frames);
  return (
    <div className="text-sm">
      <button onClick={() => setOpen((v) => !v)} className="flex w-full flex-wrap items-center gap-x-3 gap-y-1 text-left">
        {a.ok ? (
          <span className="font-medium text-good">✓ All {n} cameras started and stopped within ±1 frame</span>
        ) : (
          <span className="font-medium text-critical">
            ✕ {bad.join(", ")} {bad.length === 1 ? "is" : "are"} out of step
          </span>
        )}
        <span className="text-xs text-ink-faint">
          start spread {fmt(a.start_spread_ms, 0)} ms · end spread {fmt(a.end_spread_ms, 0)} ms · {a.common_frames} frames on every camera
          {Math.min(...frames) !== Math.max(...frames) && <> · clips {Math.min(...frames)}–{Math.max(...frames)} frames</>}
        </span>
        <span className="ml-auto text-xs text-accent">{open ? "Hide" : "Per camera"}</span>
      </button>
      {!a.ok && take.stream?.mode !== "streaming" && (
        <p className="mt-1 text-xs text-ink-muted">
          Cameras that live-stream start ~150 ms later and stop on a whole second; cameras that do not stream stop at once.
          New takes start the live stream on every camera first, so they all behave the same.
        </p>
      )}
      {open && (
        <div className="mt-2 overflow-x-auto">
          <table className="w-full text-xs">
            <thead>
              <tr>
                <th className={th}>Camera</th>
                <th className={th}>Start vs rig</th>
                <th className={th}>End vs rig</th>
                <th className={th}>Frames</th>
                <th className={th}>Clip</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(a.cameras).map(([cam, c]) => (
                <tr key={cam}>
                  <td className={`${td} font-medium`}>{cam}</td>
                  <td className={`${td} font-mono ${c.start_ok ? "" : "text-critical"}`}>{c.start_ok ? "✓ " : "✕ "}{ms(c.start_ms)}</td>
                  <td className={`${td} font-mono ${c.end_ok ? "" : "text-critical"}`}>{c.end_ok ? "✓ " : "✕ "}{ms(c.end_ms)}</td>
                  <td className={`${td} font-mono`}>{c.frames}</td>
                  <td className={`${td} font-mono text-ink-faint`}>{take.clips[cam]?.name || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="mt-1 text-[11px] text-ink-faint">
            Times on this PC's clock from each camera's clip start timecode, frame count and measured clock; ±{fmt(a.tolerance_ms, 0)} ms = 1.5 frames.
          </p>
        </div>
      )}
    </div>
  );
}
