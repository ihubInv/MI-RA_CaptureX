// WebSocket /ws: camera_status, job_progress, alert, alert_ack, verification, profile_approved.
// Events patch the TanStack Query cache so pages update without polling.
import { useEffect, useState } from "react";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { getToken } from "./client";
import type { CameraStatus, Job, Overview } from "./types";

function applyStatus(qc: QueryClient, st: CameraStatus) {
  qc.setQueryData<Overview>(["overview"], (ov) =>
    ov ? { ...ov, cameras: ov.cameras.map((c) => (c.id === st.camera_id ? { ...c, status: st } : c)) } : ov,
  );
  qc.setQueryData<Record<string, CameraStatus>>(["live-status"], (m) => ({ ...(m || {}), [st.camera_id]: st }));
}

export function useLiveEvents(): boolean {
  const qc = useQueryClient();
  const [connected, setConnected] = useState(false);
  useEffect(() => {
    let ws: WebSocket | null = null;
    let stop = false;
    let retry = 1000;
    let timer: number | undefined;
    const connect = () => {
      const t = getToken();
      const proto = location.protocol === "https:" ? "wss" : "ws";
      ws = new WebSocket(`${proto}://${location.host}/ws${t ? `?token=${encodeURIComponent(t.access_token)}` : ""}`);
      ws.onopen = () => {
        setConnected(true);
        retry = 1000;
      };
      ws.onclose = () => {
        setConnected(false);
        if (!stop) timer = window.setTimeout(connect, (retry = Math.min(retry * 2, 15000)));
      };
      ws.onmessage = (msg) => {
        const ev = JSON.parse(msg.data);
        switch (ev.type) {
          case "hello":
            (ev.camera_status as CameraStatus[]).forEach((s) => applyStatus(qc, s));
            break;
          case "camera_status":
            applyStatus(qc, ev as CameraStatus);
            break;
          case "job_progress": {
            const j = ev as Job;
            qc.setQueryData(["job", j.job_id], j);
            if (j.state === "succeeded" || j.state === "failed" || j.state === "cancelled") {
              qc.invalidateQueries({ queryKey: ["jobs"] });
              qc.invalidateQueries({ queryKey: ["sessions"] });
              qc.invalidateQueries({ queryKey: ["profiles"] });
            }
            break;
          }
          case "alert":
          case "alert_ack":
            qc.invalidateQueries({ queryKey: ["alerts"] });
            qc.invalidateQueries({ queryKey: ["overview"] });
            break;
          case "verification":
          case "profile_approved":
            qc.invalidateQueries({ queryKey: ["overview"] });
            qc.invalidateQueries({ queryKey: ["verifications"] });
            qc.invalidateQueries({ queryKey: ["profiles"] });
            break;
        }
      };
    };
    connect();
    return () => {
      stop = true;
      window.clearTimeout(timer);
      ws?.close();
    };
  }, [qc]);
  return connected;
}
