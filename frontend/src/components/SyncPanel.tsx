// Frame-level sync of the rig (spec 6): genlock, shared timecode, matching frame rate and shutter.
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { CameraSync, SyncReport } from "../api/types";
import { Card, ErrorBox, fmt, td, th } from "./ui";

export const SYNC_META: Record<SyncReport["state"], { label: string; icon: string; cls: string; hint: string }> = {
  frame_locked: {
    label: "Frame-locked",
    icon: "✓",
    cls: "text-good border-good/50 bg-good/10",
    hint: "Genlocked with matching timecode: frame N is the same instant on every camera.",
  },
  timecode_matched: {
    label: "Timecode matched",
    icon: "◐",
    cls: "text-warning border-warning/50 bg-warning/10",
    hint: "Frames can be matched by timecode, but without genlock exposures may be up to one frame apart.",
  },
  software_sync: {
    label: "Software sync",
    icon: "◐",
    cls: "text-warning border-warning/50 bg-warning/10",
    hint: "No genlock or shared timecode: CaptureX measures every camera's clock at Record and Stop and matches frames in software (nearest frame, exposures up to half a frame apart).",
  },
  unsynchronised: {
    label: "Not synchronised",
    icon: "✕",
    cls: "text-critical border-critical/60 bg-critical/15",
    hint: "Cameras run on their own clocks. Use a flash at the start of each take to match frames afterwards.",
  },
};

export function SyncChip({ state }: { state: SyncReport["state"] | undefined }) {
  if (!state) return <span className="text-xs text-ink-faint">checking…</span>;
  const m = SYNC_META[state];
  return (
    <span className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-xs font-medium ${m.cls}`}>
      <span aria-hidden>{m.icon}</span>
      {m.label}
    </span>
  );
}

export function useSync(enabled = true) {
  return useQuery({ queryKey: ["sync"], queryFn: () => api<SyncReport>("/api/sync"), refetchInterval: 15_000, enabled });
}

const yes = <span className="text-good">✓</span>;
const no = (t: string) => <span className="text-critical">✕ {t}</span>;

function Row({ c }: { c: CameraSync }) {
  const has = (code: string) => c.issues.some((i) => i.code === code);
  return (
    <tr className="border-t border-line">
      <td className={`${td} font-semibold`}>{c.camera_id}</td>
      <td className={td}>{!c.reachable ? no("offline") : c.reference_locked ? yes : no("no lock")}</td>
      <td className={td}>{c.timecode_source ? (has("TC_NOT_SHARED") ? no(c.timecode_source) : <span className="text-good">✓ {c.timecode_source}</span>) : "—"}</td>
      <td className={`${td} font-mono text-xs`}>{c.timecode || "—"}</td>
      <td className={`${td} tabular-nums ${has("TC_MISMATCH") ? "text-critical" : ""}`}>
        {c.offset_frames === null ? "—" : `${c.offset_frames > 0 ? "+" : ""}${fmt(c.offset_frames, 0)} fr`}
      </td>
      <td className={has("FPS_MISMATCH") ? `${td} text-critical` : td}>{c.frame_rate ?? "—"}</td>
      <td className={has("SHUTTER_MISMATCH") ? `${td} text-critical` : td}>{c.shutter ?? "—"}</td>
      <td className={has("BRAW") ? `${td} text-warning` : td}>{c.codec ?? "—"}</td>
    </tr>
  );
}

export default function SyncPanel() {
  const q = useSync();
  const r = q.data;
  return (
    <Card
      title={<span className="flex items-center gap-2">Frame sync <SyncChip state={r?.state} /></span>}
      actions={<button className="text-sm text-accent hover:underline" onClick={() => q.refetch()} disabled={q.isFetching}>{q.isFetching ? "Checking…" : "Check now"}</button>}
    >
      <ErrorBox error={q.error} />
      {r && (
        <>
          <p className="mb-2 text-sm text-ink-muted">{SYNC_META[r.state].hint}</p>
          {r.summary.length > 0 && (
            <ul className="mb-3 list-disc pl-5 text-sm">
              {r.summary.filter((s) => !s.startsWith("All cameras") && !s.startsWith("Timecodes match")).map((s) => <li key={s}>{s}</li>)}
            </ul>
          )}
          <details open={r.state !== "frame_locked"}>
            <summary className="cursor-pointer text-xs text-ink-faint">Per camera</summary>
            <div className="mt-1 overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr>{["Camera", "Genlock", "Timecode input", "Timecode", "Offset", "fps", "Shutter", "Codec"].map((h) => <th key={h} className={th}>{h}</th>)}</tr>
                </thead>
                <tbody>{r.cameras.map((c) => <Row key={c.camera_id} c={c} />)}</tbody>
              </table>
            </div>
            <p className="mt-2 text-xs text-ink-faint">
              Offset: how far each camera's timecode is from the rig's, in frames, after allowing for network delay.
              Genlock and timecode input are set in each camera's menu; the camera API can only read them.
            </p>
          </details>
        </>
      )}
    </Card>
  );
}
