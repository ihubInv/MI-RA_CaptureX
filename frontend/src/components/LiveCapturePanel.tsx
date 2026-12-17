// Calibration capture from the live streams: still-board snapshots matched across all cameras.
import { useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, post } from "../api/client";
import type { Board, CaptureStatus, Session, SnapResult } from "../api/types";
import { Button, Card, ErrorBox, fmt, Select } from "./ui";

export default function LiveCapturePanel({ liveIds }: { liveIds: string[] }) {
  const qc = useQueryClient();
  const sessions = useQuery({ queryKey: ["sessions"], queryFn: () => api<Session[]>("/api/sessions") });
  const boards = useQuery({ queryKey: ["boards"], queryFn: () => api<Board[]>("/api/boards") });
  const cap = useQuery({ queryKey: ["capture"], queryFn: () => api<CaptureStatus>("/api/live/capture"), refetchInterval: 700 });
  const [sid, setSid] = useState<string>("");
  const [newType, setNewType] = useState<"extrinsic" | "intrinsic">("extrinsic");
  const [snap, setSnap] = useState<SnapResult | null>(null);
  const [flash, setFlash] = useState<string | null>(null);
  const inv = () => { qc.invalidateQueries({ queryKey: ["capture"] }); qc.invalidateQueries({ queryKey: ["frames"] }); };

  const create = useMutation({
    mutationFn: () => post<Session>("/api/sessions", {
      type: newType, camera_ids: liveIds, board_id: boards.data?.[0]?.id, notes: "live-stream capture",
    }),
    onSuccess: (s) => { setSid(s.id); qc.invalidateQueries({ queryKey: ["sessions"] }); },
  });
  const start = useMutation({ mutationFn: (id: string) => post<CaptureStatus>("/api/live/capture/start", { session_id: id }), onSuccess: inv });
  const stop = useMutation({ mutationFn: () => post("/api/live/capture/stop", {}), onSuccess: inv });
  const shoot = useMutation({ mutationFn: (force: boolean) => post<SnapResult>("/api/live/capture/snap", { require_still: !force }), onSuccess: (r) => { setSnap(r); inv(); } });
  const auto = useMutation({ mutationFn: (on: boolean) => post("/api/live/capture/auto", { on }), onSuccess: inv });
  const measure = useMutation({
    mutationFn: () => post<{ offsets_ms: Record<string, number>; missing: string[] }>("/api/live/capture/flash-sync", {}),
    onSuccess: (r) => { setFlash(`Stream delays measured on ${Object.keys(r.offsets_ms).length} cameras${r.missing.length ? ` · flash not seen by ${r.missing.join(", ")}` : ""}`); inv(); },
  });

  const c = cap.data;
  const active = !!c?.active;
  const camList = Object.entries(c?.cameras ?? {}).sort();
  const sess = (sessions.data || []).filter((s) => s.type !== "verification");

  return (
    <Card title="Calibration capture from live view" actions={active && <Link to={`/sessions?open=${c!.session_id}`} className="text-xs text-accent underline">Open session {c!.session_id} →</Link>}>
      {!active ? (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <Select value={sid} onChange={setSid} placeholder="Choose a session…"
            options={sess.map((s) => ({ value: s.id, label: `${s.id} · ${s.type} · ${s.cameras.length} cams` }))} />
          <Button role="operator" kind="primary" disabled={!sid || start.isPending} onClick={() => start.mutate(sid)}>Start capture</Button>
          <span className="text-ink-faint">or new</span>
          <Select value={newType} onChange={setNewType} options={[{ value: "extrinsic", label: "extrinsic (all cameras)" }, { value: "intrinsic", label: "intrinsic" }]} />
          <Button role="operator" disabled={!liveIds.length || !boards.data?.length || create.isPending} onClick={() => create.mutate()}>
            + New session ({liveIds.length} live cameras)
          </Button>
          <p className="w-full text-xs text-ink-faint">
            Frames are taken from the 1080p live streams (no card needed). Hold the ChArUco board still in each pose: a snapshot is
            only taken when every camera sees no motion, so all 16 pictures show the same moment.
          </p>
        </div>
      ) : (
        <div className="space-y-3 text-sm">
          <div className="flex flex-wrap items-center gap-2">
            <span className={`rounded border px-2 py-0.5 font-medium ${c!.all_still ? "border-good/50 text-good" : "border-warning/50 text-warning"}`}>
              {c!.all_still ? "● Board still: ready" : "◐ Moving…"}
            </span>
            <span className="text-ink-muted">{c!.snaps} snapshots</span>
            <Button role="operator" kind="primary" disabled={shoot.isPending} onClick={() => shoot.mutate(false)}>📷 Snap</Button>
            <Button role="operator" kind="ghost" disabled={shoot.isPending} onClick={() => shoot.mutate(true)} title="Ignore the stillness check">Snap anyway</Button>
            <label className="flex items-center gap-1">
              <input type="checkbox" checked={!!c!.auto} onChange={(e) => auto.mutate(e.target.checked)} />
              Auto (snap each new still pose)
            </label>
            <Button role="operator" disabled={measure.isPending} onClick={() => measure.mutate()} title="Fire one flash all cameras see, then press within 10 s">⚡ Measure stream delays</Button>
            <Button role="operator" kind="danger" onClick={() => stop.mutate()}>■ Stop capture</Button>
          </div>
          {flash && <div className="text-xs text-good">{flash}</div>}
          {snap && (
            <div className={`text-xs ${snap.ok ? "text-good" : "text-warning"}`}>
              {snap.ok
                ? <>✓ Frame {snap.frame}: board seen by {snap.boards} cameras, matched within {fmt(snap.max_match_ms, 0)} ms</>
                : <>✕ Not taken: {snap.reason}{snap.moving?.length ? ` (${snap.moving.join(", ")})` : ""}</>}
            </div>
          )}
          <div className="grid grid-cols-4 gap-1 text-[11px] sm:grid-cols-8">
            {camList.map(([id, v]) => {
              const corners = c!.last?.corners?.[id];
              return (
                <div key={id} className={`rounded border px-1.5 py-1 ${!v.connected ? "border-critical/60" : v.still ? "border-good/50" : "border-warning/50"}`}>
                  <div className="font-semibold">{id}</div>
                  <div className="text-ink-muted">{!v.connected ? "no stream" : v.still ? "still" : `moving ${fmt(v.motion, 1)}`}</div>
                  <div className="text-ink-faint">
                    {corners !== undefined ? (corners ? `${corners} pts` : "no board") : "—"}
                    {v.offset_ms !== null && v.offset_ms !== undefined && <> · +{fmt(v.offset_ms, 0)} ms</>}
                  </div>
                </div>
              );
            })}
          </div>
          <p className="text-xs text-ink-faint">
            Next: open the session → Detect corners → Review QC → Calibration. The Frame match view there shows every snapshot on all cameras side by side.
          </p>
        </div>
      )}
      <ErrorBox error={create.error || start.error || stop.error || shoot.error || auto.error || measure.error} />
    </Card>
  );
}
