import { useEffect, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, ApiError, can, post } from "../api/client";
import type { Health, Job, MoveStatus, Role } from "../api/types";

// ---- status vocabulary (spec 9.1): colour + icon + label, never colour alone ----
export const MOVE_META: Record<MoveStatus, { label: string; icon: string; cls: string; hex: string }> = {
  stable: { label: "Stable", icon: "✓", cls: "text-good border-good/50 bg-good/10", hex: "#0aac23" },
  watch: { label: "Watch", icon: "◐", cls: "text-warning border-warning/50 bg-warning/10", hex: "#fbb315" },
  moved: { label: "Moved", icon: "✕", cls: "text-critical border-critical/60 bg-critical/15", hex: "#dc3c3d" },
  optics_changed: { label: "Optics changed", icon: "◎", cls: "text-serious border-serious/50 bg-serious/10", hex: "#f18a59" },
  not_verified: { label: "Not verified", icon: "?", cls: "text-ink-muted border-line-strong bg-surface-3", hex: "#8a8a8a" },
};

export const HEALTH_META: Record<Health, { label: string; dot: string }> = {
  online: { label: "Online", dot: "bg-good" },
  degraded: { label: "Degraded", dot: "bg-warning" },
  offline: { label: "Offline", dot: "bg-critical" },
  unknown: { label: "Unknown", dot: "bg-ink-faint" },
};

export const ACTION_TEXT: Record<string, string> = {
  none: "No action",
  extrinsic_recalibration: "Recalibrate extrinsics",
  intrinsic_check: "Check intrinsics / lens",
  intrinsic_and_extrinsic: "Recalibrate intrinsics + extrinsics",
  network_check: "Check network / power",
  recheck: "Re-check after next session",
  selective_extrinsic_recalibration: "Selective extrinsic recalibration",
  full_extrinsic_recalibration: "Full extrinsic recalibration",
  replace_target_and_recheck: "Re-place target and re-run",
};

export function MoveChip({ status, small }: { status: MoveStatus | null | undefined; small?: boolean }) {
  const m = MOVE_META[status || "not_verified"];
  return (
    <span className={`inline-flex items-center gap-1 rounded border font-medium ${m.cls} ${small ? "px-1.5 text-[11px]" : "px-2 py-0.5 text-xs"}`}>
      <span aria-hidden>{m.icon}</span>
      {m.label}
    </span>
  );
}

export function HealthDot({ state }: { state: Health | undefined }) {
  const m = HEALTH_META[state || "unknown"];
  return (
    <span className="inline-flex items-center gap-1.5 text-xs text-ink-muted">
      <span className={`h-2 w-2 rounded-full ${m.dot}`} aria-hidden />
      {m.label}
    </span>
  );
}

// ---- layout ----
export function Card({ title, actions, children, className = "" }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`rounded-xl border border-line bg-surface-1 shadow-card ${className}`}>
      {(title || actions) && (
        <header className="flex items-center justify-between gap-3 border-b border-line px-5 py-3">
          <h2 className="text-sm font-semibold tracking-tight text-ink">{title}</h2>
          <div className="flex items-center gap-2">{actions}</div>
        </header>
      )}
      <div className="p-5">{children}</div>
    </section>
  );
}

export function PageTitle({ title, sub, actions }: { title: string; sub?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="mb-6 flex flex-wrap items-end justify-between gap-3 border-b border-line pb-5">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
        {sub && <p className="mt-1 text-sm text-ink-muted">{sub}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}

export function Stat({ label, value, sub, tone }: { label: string; value: ReactNode; sub?: ReactNode; tone?: "warn" | "bad" }) {
  return (
    <div className="rounded-xl border border-line bg-surface-1 px-5 py-4 shadow-card">
      <div className="text-[11px] font-medium uppercase tracking-wider text-ink-faint">{label}</div>
      <div className={`mt-1.5 text-2xl font-semibold tracking-tight tabular-nums ${tone === "bad" ? "text-critical" : tone === "warn" ? "text-warning" : ""}`}>{value}</div>
      {sub && <div className="mt-0.5 text-xs text-ink-faint">{sub}</div>}
    </div>
  );
}

export function Button({
  children,
  onClick,
  kind = "default",
  disabled,
  role,
  type = "button",
  title,
}: {
  children: ReactNode;
  onClick?: () => void;
  kind?: "default" | "primary" | "danger" | "ghost";
  disabled?: boolean;
  role?: Role;
  type?: "button" | "submit";
  title?: string;
}) {
  const allowed = !role || can(role);
  const cls = {
    default: "border-line-strong bg-surface-2 text-ink hover:border-[#465063] hover:bg-surface-3",
    primary: "border-brand-blue bg-brand-blue text-white shadow-sm hover:bg-brand-sky hover:border-brand-sky",
    danger: "border-critical/70 bg-critical/15 text-critical hover:bg-critical/25",
    ghost: "border-transparent hover:bg-surface-2",
  }[kind];
  return (
    <button
      type={type}
      onClick={onClick}
      disabled={disabled || !allowed}
      title={!allowed ? `Needs the ${role} role` : title}
      className={`inline-flex items-center justify-center gap-1.5 rounded-md border px-3.5 py-1.5 text-sm font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-40 ${cls}`}
    >
      {children}
    </button>
  );
}

export function ErrorBox({ error }: { error: unknown }) {
  if (!error) return null;
  const e = error as ApiError;
  return (
    <div className="rounded-lg border border-critical/50 bg-critical/10 px-3.5 py-2.5 text-sm" role="alert">
      <div className="font-medium text-critical">{e.code ? `${e.code}: ` : ""}{e.message || String(error)}</div>
      {e.advice && <div className="mt-1 text-ink">{e.advice}</div>}
      {e.details && Object.keys(e.details).filter((k) => k !== "advice").length > 0 && (
        <pre className="mt-1 max-h-40 overflow-auto text-xs text-ink-muted">{JSON.stringify(Object.fromEntries(Object.entries(e.details).filter(([k]) => k !== "advice")), null, 1)}</pre>
      )}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="rounded-xl border border-dashed border-line-strong px-4 py-10 text-center text-sm text-ink-muted">{children}</div>;
}

export const fmt = (v: number | null | undefined, d = 2, unit = "") =>
  v === null || v === undefined || Number.isNaN(v) ? "—" : `${(Math.abs(v) < 0.5 * 10 ** -d ? 0 : v).toFixed(d)}${unit}`;

/** Rig versions are MAJOR.MINOR ("v1.2"); intrinsic profiles have their own ids ("I0001"). */
export const ver = (v: string | null | undefined) => (!v ? "—" : /^\d/.test(v) ? `v${v}` : v);

/** API timestamps are UTC; treat any string without an offset as UTC too. */
export const parseTs = (iso: string) => new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);

export function ago(iso: string | null | undefined): string {
  if (!iso) return "—";
  const s = (Date.now() - parseTs(iso).getTime()) / 1000;
  if (s < 60) return `${Math.max(0, Math.round(s))} s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

export const when = (iso: string | null | undefined) => (iso ? parseTs(iso).toLocaleString() : "—");

/** Job progress, live from the WebSocket with a slow poll as fallback. */
export function JobPanel({ jobId, onDone }: { jobId: string | null; onDone?: (j: Job) => void }) {
  const q = useQuery({
    queryKey: ["job", jobId],
    queryFn: () => api<Job>(`/api/jobs/${jobId}`),
    enabled: !!jobId,
    refetchInterval: (qq) => (qq.state.data && ["succeeded", "failed", "cancelled"].includes(qq.state.data.state) ? false : 3000),
  });
  const j = q.data;
  const [stopping, setStopping] = useState(false);
  const [notified, setNotified] = useState<string | null>(null);
  useEffect(() => {
    if (j && j.state === "succeeded" && notified !== j.job_id) {
      setNotified(j.job_id);
      onDone?.(j);
    }
  }, [j, notified, onDone]);
  if (!jobId) return null;
  if (!j) return <div className="text-sm text-ink-muted">Starting job…</div>;
  const pct = Math.round((j.progress || 0) * 100);
  return (
    <div className="space-y-2 rounded border border-line bg-surface-2 p-3 text-sm">
      <div className="flex items-center justify-between">
        <span className="font-medium">
          {j.type} <span className="font-mono text-xs text-ink-faint">{j.job_id.slice(0, 8)}</span>
        </span>
        <span className="flex items-center gap-2">
          <span className={j.state === "failed" ? "text-critical" : j.state === "succeeded" ? "text-good" : "text-ink-muted"}>
            {j.state === "succeeded" ? "✓ done" : j.state === "failed" ? "✕ failed" : j.state === "cancelled" ? "■ cancelled"
              : `${stopping ? "stopping" : j.stage || j.state} · ${pct}%`}
          </span>
          {(j.state === "queued" || j.state === "running") && can("operator") && (
            <button className="rounded border border-line-strong px-2 py-0.5 text-xs hover:bg-surface-3 disabled:opacity-50" disabled={stopping}
              onClick={() => { setStopping(true); post(`/api/jobs/${j.job_id}/cancel`).then(() => q.refetch()).catch(() => setStopping(false)); }}>
              Cancel
            </button>
          )}
        </span>
      </div>
      <div className="h-1.5 overflow-hidden rounded bg-surface-3" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
        <div className={`h-full ${j.state === "failed" ? "bg-critical" : "bg-accent"} transition-all`} style={{ width: `${pct}%` }} />
      </div>
      {j.message && <div className="text-ink-muted">{j.message}</div>}
      {j.error && j.state !== "cancelled" && <ErrorBox error={Object.assign(new ApiError(500, j.error.code, j.error.message, j.error.details || {}))} />}
      {j.log_tail.length > 0 && (
        <details>
          <summary className="cursor-pointer text-xs text-ink-faint">Log ({j.log_tail.length} lines)</summary>
          <pre className="mt-1 max-h-48 overflow-auto font-mono text-xs text-ink-muted">{j.log_tail.join("\n")}</pre>
        </details>
      )}
    </div>
  );
}

export function Select<T extends string | number>({
  value,
  onChange,
  options,
  placeholder,
}: {
  value: T | "";
  onChange: (v: T) => void;
  options: { value: T; label: string }[];
  placeholder?: string;
}) {
  return (
    <select
      value={value as any}
      onChange={(e) => {
        const o = options.find((x) => String(x.value) === e.target.value);
        if (o) onChange(o.value);
      }}
      className="rounded border border-line-strong bg-surface-2 px-2 py-1.5 text-sm"
    >
      {placeholder && <option value="">{placeholder}</option>}
      {options.map((o) => (
        <option key={String(o.value)} value={String(o.value)}>
          {o.label}
        </option>
      ))}
    </select>
  );
}

export const inputCls =
  "rounded-md border border-line-strong bg-surface-0 px-2.5 py-1.5 text-sm text-ink placeholder:text-ink-faint transition-colors hover:border-[#465063] focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/25";
export const th = "px-3 py-2.5 text-left text-[11px] font-medium uppercase tracking-wider text-ink-faint";
export const td = "px-3 py-2 align-top";
