import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import FrameMatch from "../components/FrameMatch";
import TakeFetch from "../components/TakeFetch";
import TakeImport from "../components/TakeImport";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, can, getToken, post } from "../api/client";
import type { Alignment, Board, Camera, Job, Session, SessionType } from "../api/types";
import { Button, Card, Empty, ErrorBox, fmt, inputCls, JobPanel, PageTitle, Select, td, th, when } from "../components/ui";

const TYPES: { value: SessionType; label: string; hint: string }[] = [
  { value: "intrinsic", label: "Intrinsic", hint: "One camera at a time; board across the whole frame, near and far, tilted ±30°." },
  { value: "extrinsic", label: "Extrinsic", hint: "All cameras recording; walk the board through the volume so neighbours see it together." },
  { value: "world_ref", label: "World reference", hint: "Board flat at the volume centre, long side along +X, 10 s." },
  { value: "verification", label: "Verification", hint: "Target tower on its floor marks, all cameras, 5 s." },
];

function NewSession({ onCreated }: { onCreated: (s: Session) => void }) {
  const cams = useQuery({ queryKey: ["cameras"], queryFn: () => api<Camera[]>("/api/cameras") });
  const boards = useQuery({ queryKey: ["boards"], queryFn: () => api<Board[]>("/api/boards") });
  const [type, setType] = useState<SessionType>("extrinsic");
  const [board, setBoard] = useState<number | "">("");
  // Preselect the board used last time (or the only/first board), so it need not be chosen every time.
  useEffect(() => {
    const list = boards.data || [];
    if (board !== "" || !list.length) return;
    let last: number | null = null;
    try { last = Number(localStorage.getItem("vrcs.lastBoard")) || null; } catch { /* storage blocked */ }
    setBoard(list.find((b) => b.id === last)?.id ?? list[0].id);
  }, [boards.data, board]);
  const [targets, setTargets] = useState<number[]>([]);
  const [sel, setSel] = useState<Set<string> | null>(null);
  const [notes, setNotes] = useState("");
  const chosen = sel ?? new Set((cams.data || []).map((c) => c.id));
  const m = useMutation({
    mutationFn: () => post<Session>("/api/sessions", { type, camera_ids: [...chosen], board_id: board, notes, target_board_ids: type === "verification" ? targets : [] }),
    onSuccess: (s) => {
      try { if (board !== "") localStorage.setItem("vrcs.lastBoard", String(board)); } catch { /* storage blocked */ }
      onCreated(s);
    },
  });
  return (
    <Card title="New session (FR-06)">
      <div className="grid gap-3 md:grid-cols-[180px_1fr]">
        <label className="text-sm text-ink-muted">Type</label>
        <div>
          <Select value={type} onChange={(v) => setType(v)} options={TYPES} />
          <p className="mt-1 text-xs text-ink-faint">{TYPES.find((t) => t.value === type)?.hint}</p>
        </div>
        <label className="text-sm text-ink-muted">{type === "verification" ? "Reference board" : "Board"}</label>
        <Select value={board} onChange={(v) => setBoard(v)} placeholder="Choose a board" options={(boards.data || []).map((b) => ({ value: b.id, label: `${b.board_key} (${b.squares_x}×${b.squares_y}, ${b.square_mm} mm)` }))} />
        {type === "verification" && (
          <>
            <label className="text-sm text-ink-muted">Target boards</label>
            <div className="flex flex-wrap gap-2 text-sm">
              {(boards.data || []).map((b) => (
                <label key={b.id} className="flex items-center gap-1">
                  <input type="checkbox" checked={targets.includes(b.id)} onChange={() => setTargets((t) => (t.includes(b.id) ? t.filter((x) => x !== b.id) : [...t, b.id]))} />
                  {b.board_key} <span className="text-ink-faint">ids from {b.marker_id_offset}</span>
                </label>
              ))}
              <p className="w-full text-xs text-ink-faint">Each camera should see at least two target boards for a sub-millimetre check.</p>
            </div>
          </>
        )}
        <label className="text-sm text-ink-muted">Cameras</label>
        <div className="flex flex-wrap gap-1.5">
          {(cams.data || []).map((c) => (
            <button key={c.id} type="button" onClick={() => { const n = new Set(chosen); n.has(c.id) ? n.delete(c.id) : n.add(c.id); setSel(n); }}
                    className={`rounded border px-2 py-0.5 text-xs ${chosen.has(c.id) ? "border-accent bg-accent/20" : "border-line-strong text-ink-faint"}`}>
              {c.id}
            </button>
          ))}
        </div>
        <label className="text-sm text-ink-muted">Notes</label>
        <input className={inputCls} value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="Board batch, lighting, anything unusual" />
      </div>
      <div className="mt-3 flex items-center gap-3">
        <Button kind="primary" role="operator" disabled={!board || !chosen.size || m.isPending} onClick={() => m.mutate()}>Create session</Button>
        <span className="text-xs text-ink-faint">Lens, format and sync state are read from each camera now.</span>
      </div>
      <div className="mt-2"><ErrorBox error={m.error} /></div>
    </Card>
  );
}

const METHOD_TEXT: Record<Alignment["method"], string> = {
  timecode: "Matched by shared timecode",
  clock: "Matched by measured camera clocks (software sync)",
  live: "Captured from the live streams (still board)",
  flash: "Matched by the flash",
  none: "Not matched",
};

function AlignmentCard({ a }: { a: Alignment }) {
  const tone = a.method === "none" ? "border-critical/60" : a.genlocked ? "border-good/50" : "border-warning/50";
  return (
    <section className={`rounded-lg border bg-surface-1 p-4 ${tone}`}>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-semibold">
          {a.method === "none" ? "✕ " : a.genlocked ? "✓ " : "◐ "}{METHOD_TEXT[a.method]} · {a.common_frames} common frames
        </h2>
        <span className="text-xs text-ink-muted">{a.accuracy}</span>
      </div>
      {a.method === "clock" && (
        <p className="mt-1 text-xs text-ink-muted">
          Take {a.take_id ?? "?"} · chosen exposures {fmt(a.phase_spread_ms ?? 0, 0)} ms apart (1 frame = {a.fps ? fmt(1000 / a.fps, 1) : "?"} ms).
          Without genlock the sensors are not phase-locked; this is the closest match possible.
        </p>
      )}
      {a.notes.length > 0 && <ul className="mt-2 list-disc pl-5 text-xs text-ink-muted">{a.notes.map((n) => <li key={n}>{n}</li>)}</ul>}
      <div className="mt-2 flex flex-wrap gap-1.5 text-xs">
        {Object.entries(a.offsets).sort().map(([c, o]) => (
          <span key={c} className="rounded border border-line px-1.5 py-0.5" title="clip frame = session frame + offset">
            {c} <span className="text-ink-faint">{o >= 0 ? "+" : ""}{o}</span>
            {a.method === "flash" && a.flash[c] && <span className="text-ink-faint"> · flash @{a.flash[c].frame}</span>}
            {a.method === "timecode" && a.start_timecodes[c] && <span className="font-mono text-ink-faint"> · {a.start_timecodes[c]}</span>}
            {a.method === "clock" && a.clock?.[c] && (
              <span className="text-ink-faint" title="how far this camera's chosen frame is exposed from the session instant; ± clock measurement">
                {" "}· {a.clock[c].residual_ms >= 0 ? "+" : ""}{fmt(a.clock[c].residual_ms, 1)} ms ±{fmt(a.clock[c].uncertainty_ms, 1)}
              </span>
            )}
          </span>
        ))}
      </div>
    </section>
  );
}

function DeleteSession({ s, onDeleted }: { s: Session; onDeleted: () => void }) {
  const [asking, setAsking] = useState(false);
  const del = useMutation({
    mutationFn: () => api<{ deleted: string; files_left: string[] }>(`/api/sessions/${s.id}`, { method: "DELETE" }),
    onSuccess: onDeleted,
  });
  if (!can("admin")) return null;
  const frames = s.cameras.reduce((n, c) => n + (c.frames_total || 0), 0);
  return (
    <div className="flex flex-col items-end gap-2">
      {!asking ? (
        <button className="rounded border border-critical/50 px-3 py-1 text-xs text-critical hover:bg-critical/10" onClick={() => setAsking(true)}>
          🗑 Delete session
        </button>
      ) : (
        <div className="rounded border border-critical/60 bg-surface-1 p-3 text-sm" role="alertdialog" aria-label="Confirm delete">
          <div className="font-semibold text-critical">Delete {s.id} permanently?</div>
          <div className="mt-1 text-xs text-ink-muted">
            Removes the session and its folder on this PC ({s.cameras.length} cameras, {frames} frames, clips, detections).
            The recordings on the cameras' SSDs are not touched. Sessions used by a calibration are kept.
          </div>
          <div className="mt-2 flex justify-end gap-2">
            <Button kind="ghost" onClick={() => { setAsking(false); del.reset(); }}>Cancel</Button>
            <Button kind="danger" role="admin" disabled={del.isPending} onClick={() => del.mutate()}>{del.isPending ? "Deleting…" : "Delete permanently"}</Button>
          </div>
          <ErrorBox error={del.error} />
        </div>
      )}
    </div>
  );
}

function SessionDetail({ s, onDeleted }: { s: Session; onDeleted: () => void }) {
  const qc = useQueryClient();
  const [job, setJob] = useState<string | null>(null);
  const [source, setSource] = useState("");
  const [every, setEvery] = useState(10);
  const [sync, setSync] = useState<"auto" | "clock" | "timecode" | "flash" | "none">("auto");
  const [upCam, setUpCam] = useState(s.cameras[0]?.camera_id || "");
  const run = useMutation({
    mutationFn: ({ path, body }: { path: string; body: any }) => post<Job>(`/api/sessions/${s.id}/${path}`, body),
    onSuccess: (j) => setJob(j.job_id),
  });
  const upload = useMutation({
    mutationFn: async (files: FileList) => {
      const fd = new FormData();
      fd.append("camera_id", upCam);
      Array.from(files).forEach((f) => fd.append("files", f));
      const t = getToken();
      return api(`/api/sessions/${s.id}/upload`, { method: "POST", body: fd, headers: t ? { Authorization: `Bearer ${t.access_token}` } : {} });
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ["sessions"] }),
  });
  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <div className="font-mono text-sm">{s.id}</div>
          <div className="text-xs text-ink-faint">{s.type} · {s.cameras.length} cameras · {s.status}{s.notes ? ` · ${s.notes}` : ""}</div>
        </div>
        <DeleteSession s={s} onDeleted={onDeleted} />
      </div>
      <div className="grid gap-4 xl:grid-cols-2">
        <Card title="Fetch a take from the cameras (network)">
          <TakeFetch sid={s.id} sessionCameras={s.cameras.map((c) => c.camera_id)} onJob={setJob} />
        </Card>
        <Card title="Import a take from a folder (copied SSDs / Resolve renders)">
          <TakeImport sid={s.id} sessionCameras={s.cameras.map((c) => c.camera_id)} onJob={setJob} />
        </Card>
      </div>
      <div className="grid gap-4 lg:grid-cols-3">
        <Card title="1 · Bring in footage">
          <p className="mb-2 text-xs text-ink-faint">Folder on this workstation with one CAM_xx sub-folder per camera (or CAM_xx in file names).</p>
          <div className="flex gap-2">
            <input className={`${inputCls} flex-1`} value={source} onChange={(e) => setSource(e.target.value)} placeholder="D:\\shoots\\2026-12-16\\extrinsic" />
            <Button role="operator" disabled={!source} onClick={() => run.mutate({ path: "import", body: { source } })}>Import</Button>
          </div>
          <div className="mt-3 flex items-center gap-2 text-sm">
            <span className="text-ink-muted">or upload to</span>
            <Select value={upCam} onChange={setUpCam} options={s.cameras.map((c) => ({ value: c.camera_id, label: c.camera_id }))} />
            <label className="cursor-pointer rounded border border-line-strong bg-surface-2 px-2 py-1 text-xs hover:bg-surface-3">
              Choose files
              <input type="file" multiple className="hidden" onChange={(e) => e.target.files && upload.mutate(e.target.files)} />
            </label>
          </div>
          <ErrorBox error={upload.error} />
          {upload.isSuccess && <div className="mt-1 text-xs text-good">✓ uploaded</div>}
          <p className="mt-3 text-xs text-ink-muted">
            No cards in the cameras? <Link to="/live" className="text-accent underline">Capture from the live view →</Link>
          </p>
        </Card>
        <Card title="2 · Extract frames (FR-08)">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            every <input type="number" min={1} className={`${inputCls} w-20`} value={every} onChange={(e) => setEvery(+e.target.value)} /> frames
            <Select value={sync} onChange={(v) => setSync(v)} options={[
              { value: "auto", label: "Match: auto" }, { value: "clock", label: "Match: camera clocks" },
              { value: "timecode", label: "Match: timecode" },
              { value: "flash", label: "Match: flash" }, { value: "none", label: "Match: none" },
            ]} />
            <Button role="operator" onClick={() => run.mutate({ path: "extract", body: { every, sync } })}>Extract</Button>
          </div>
          <p className="mt-2 text-xs text-ink-faint">
            Frame N is matched across cameras: by the camera clocks CaptureX measured at Record/Stop, else by shared timecode, else by one flash every camera saw (fire it in the first minute).
            BRAW cannot be decoded: record ProRes or export stills from Resolve.
          </p>
        </Card>
        <Card title="3 · Detect & QC (FR-09, FR-11)">
          <div className="flex gap-2">
            <Button role="operator" onClick={() => run.mutate({ path: "detect", body: {} })}>Detect corners</Button>
            <Link to={`/sessions/${s.id}/qc`} className="rounded border border-line-strong bg-surface-2 px-3 py-1.5 text-sm hover:bg-surface-3">Review QC →</Link>
          </div>
        </Card>
      </div>
      <ErrorBox error={run.error} />
      <JobPanel jobId={job} onDone={() => qc.invalidateQueries({ queryKey: ["sessions"] })} />
      {s.alignment && "method" in s.alignment && s.alignment.method !== "live" && <AlignmentCard a={s.alignment as Alignment} />}
      <FrameMatch sid={s.id} alignment={s.alignment as Alignment} />
      <Card title="Cameras in this session">
        <table className="w-full text-sm">
          <thead><tr><th className={th}>Camera</th><th className={th}>Frames</th><th className={th}>Kept after QC</th><th className={th}>Resolution</th><th className={th}>fps</th><th className={th}>Timecode source / ref lock</th></tr></thead>
          <tbody>
            {s.cameras.map((c) => (
              <tr key={c.camera_id} className="border-t border-line">
                <td className={td}>{c.camera_id}</td><td className={td}>{c.frames_total ?? "—"}</td>
                <td className={td}>{c.frames_kept ?? "—"}{!!c.frames_total && c.frames_kept !== null && c.frames_kept < 15 && <span className="ml-2 text-warning">◐ few frames</span>}</td>
                <td className={td}>{Array.isArray(c.resolution) ? c.resolution.join("×") : c.resolution ?? "—"}</td>
                <td className={td}>{c.fps ?? "—"}</td>
                <td className={`${td} font-mono text-xs`}>{s.sync?.[c.camera_id] ? `${s.sync[c.camera_id].timecode_source ?? "?"} · ${s.sync[c.camera_id].reference_locked ? "locked" : "unlocked"}` : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </div>
  );
}

export default function SessionsPage() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["sessions"], queryFn: () => api<Session[]>("/api/sessions") });
  const [params] = useSearchParams();
  const [open, setOpen] = useState<string | null>(params.get("open"));
  const [creating, setCreating] = useState(false);
  const cur = (q.data || []).find((s) => s.id === open);
  return (
    <div>
      <PageTitle title="Sessions" sub="Capture, import, extract, detect, review" actions={<Button role="operator" onClick={() => setCreating((v) => !v)}>{creating ? "Close" : "New session"}</Button>} />
      {creating && (
        <div className="mb-4">
          <NewSession onCreated={(s) => { setCreating(false); setOpen(s.id); qc.invalidateQueries({ queryKey: ["sessions"] }); }} />
        </div>
      )}
      <ErrorBox error={q.error} />
      <div className="grid gap-4 xl:grid-cols-[minmax(320px,420px)_1fr]">
        <Card title="All sessions">
          {q.data && q.data.length === 0 && <Empty>No sessions yet.</Empty>}
          <ul className="max-h-[70vh] space-y-1 overflow-auto">
            {(q.data || []).map((s) => (
              <li key={s.id}>
                <button onClick={() => setOpen(s.id)} className={`w-full rounded px-2 py-1.5 text-left text-sm hover:bg-surface-2 ${open === s.id ? "bg-surface-3" : ""}`}>
                  <div className="flex justify-between"><span className="font-mono text-xs">{s.id}</span><span className="text-xs text-ink-muted">{s.type}</span></div>
                  <div className="text-xs text-ink-faint">{when(s.started_at)} · {s.operator} · {s.cameras.length} cams · {s.status}</div>
                </button>
              </li>
            ))}
          </ul>
        </Card>
        <div>{cur ? <SessionDetail key={cur.id} s={cur} onDeleted={() => { setOpen(null); qc.invalidateQueries({ queryKey: ["sessions"] }); }} /> : <Empty>Choose a session.</Empty>}</div>
      </div>
    </div>
  );
}
