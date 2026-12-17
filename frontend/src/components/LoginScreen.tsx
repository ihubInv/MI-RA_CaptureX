// Full-page sign-in for MI-RA CaptureX: brand panel on the left, form on the right.
import { useState, type FormEvent, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, post, setToken } from "../api/client";
import type { SetupStatus, Token } from "../api/types";
import { Icon, type IconName } from "./icons";
import RigSetup from "./RigSetup";

function loginError(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.code === "BAD_LOGIN" || e.status === 401) return "Wrong user name or password.";
    if (e.status >= 500) return "The server had a problem. Try again in a moment.";
    return e.message;
  }
  return "Cannot reach the MI-RA CaptureX server. Is start-vrcs.bat running?";
}

function Field({
  icon,
  label,
  children,
}: {
  icon: IconName;
  label: string;
  children: ReactNode;
}) {
  return (
    <label className="block">
      <span className="mb-1.5 block text-xs font-medium text-ink-muted">{label}</span>
      <span className="relative block">
        <span className="pointer-events-none absolute inset-y-0 left-3 flex items-center text-ink-faint">
          <Icon name={icon} />
        </span>
        {children}
      </span>
    </label>
  );
}

const fieldCls =
  "w-full rounded-lg border border-line-strong bg-surface-0 py-2.5 pl-10 pr-3 text-sm text-ink placeholder:text-ink-faint transition-colors hover:border-[#465063] focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/25";

/** Rig setup before anyone signs in: only offered on the server machine itself. */
function SetupScreen({ onBack }: { onBack: () => void }) {
  return (
    <div className="min-h-full bg-surface-0">
      <header className="sticky top-0 z-10 flex items-center justify-between border-b border-line bg-surface-1/90 px-6 py-3 backdrop-blur">
        <div className="flex items-center gap-4">
          <img src="/mira-wordmark-dark.png" alt="MIRA" className="h-8" />
          <div className="leading-tight">
            <div className="text-sm font-semibold">
              MI-RA <span className="brand-text">CaptureX</span>
            </div>
            <div className="text-[11px] text-ink-faint">Rig setup</div>
          </div>
        </div>
        <button onClick={onBack} className="inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-sm text-ink-muted hover:bg-surface-2 hover:text-ink">
          <Icon name="back" /> Back to sign in
        </button>
      </header>
      <div className="mx-auto max-w-6xl px-6 py-8">
        <h1 className="text-2xl font-semibold tracking-tight">Rig setup</h1>
        <p className="mb-6 mt-1 text-sm text-ink-muted">Connect this PC to the camera switch, find the cameras and save the camera list. Available here because you are on the server machine.</p>
        <RigSetup />
      </div>
    </div>
  );
}

export default function LoginScreen() {
  const status = useQuery({ queryKey: ["setup", "status"], queryFn: () => api<SetupStatus>("/api/setup/status"), retry: false });
  const [setup, setSetup] = useState(false);
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [show, setShow] = useState(false);
  const qc = useQueryClient();
  const m = useMutation({
    mutationFn: () => post<Token>("/api/auth/login", { name: name.trim(), password }),
    onSuccess: (t) => {
      setToken(t);
      qc.invalidateQueries();
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (name.trim() && password) m.mutate();
  };

  if (setup) return <SetupScreen onBack={() => setSetup(false)} />;
  const st = status.data;
  return (
    <div className="flex min-h-full bg-surface-0">
      {/* Brand panel */}
      <div className="relative hidden flex-1 overflow-hidden border-r border-line lg:flex lg:flex-col lg:justify-between lg:p-12">
        <div className="pointer-events-none absolute -left-40 -top-40 h-[34rem] w-[34rem] rounded-full bg-brand-orange/10 blur-3xl" />
        <div className="pointer-events-none absolute -bottom-48 -right-32 h-[38rem] w-[38rem] rounded-full bg-brand-blue/15 blur-3xl" />
        <div
          className="pointer-events-none absolute inset-0 opacity-[0.07]"
          style={{ backgroundImage: "radial-gradient(#ffffff 1px, transparent 1px)", backgroundSize: "22px 22px" }}
        />
        <div className="relative text-xs font-medium uppercase tracking-[0.25em] text-ink-faint">IIT Mandi iHub · Multimodal Lab</div>
        <div className="relative max-w-xl">
          <img src="/mira-logo-dark.png" alt="MIRA — A symphony of senses in the digital realm" className="w-[26rem] max-w-full" />
          <div className="mt-10 text-4xl font-semibold tracking-tight">
            MI-RA <span className="brand-text">CaptureX</span>
          </div>
          <div className="mt-2 text-lg text-ink-muted">Advanced Multimodal Data Capture</div>
          <div className="mt-8 flex flex-wrap gap-2 text-xs text-ink-muted">
            {["16-camera volumetric rig", "Frame-level software sync", "Live view", "Calibration & QC"].map((t) => (
              <span key={t} className="rounded-full border border-line-strong bg-surface-1/70 px-3 py-1">
                {t}
              </span>
            ))}
          </div>
        </div>
        <div className="relative text-xs text-ink-faint">Blackmagic PYXIS 6K · capture, sync, calibrate, monitor</div>
      </div>

      {/* Sign-in form */}
      <div className="flex w-full items-center justify-center px-6 py-12 lg:w-[30rem] lg:shrink-0">
        <div className="w-full max-w-sm">
          <div className="mb-10 lg:hidden">
            <img src="/mira-wordmark-dark.png" alt="MIRA" className="w-48" />
            <div className="mt-4 text-2xl font-semibold tracking-tight">
              MI-RA <span className="brand-text">CaptureX</span>
            </div>
            <div className="text-sm text-ink-muted">Advanced Multimodal Data Capture</div>
          </div>

          {st && !st.configured && (
            <div className="mb-8 rounded-lg border border-warning/50 bg-warning/10 px-4 py-3 text-sm">
              <div className="font-medium text-warning">◐ The camera network is not set up yet</div>
              <div className="mt-1 text-ink-muted">
                {st.can_setup ? "Set this PC's static IP and find the cameras first." : "Open MI-RA CaptureX on the server machine, or sign in as admin, to set it up."}
              </div>
              {st.can_setup && (
                <button onClick={() => setSetup(true)} className="mt-2 font-medium text-accent hover:underline">
                  Open rig setup →
                </button>
              )}
            </div>
          )}

          <h1 className="text-2xl font-semibold tracking-tight">Sign in</h1>
          <p className="mt-1 text-sm text-ink-muted">Use your MI-RA CaptureX account to continue.</p>

          <form onSubmit={submit} className="mt-8 space-y-5">
            <Field icon="user" label="User name">
              <input
                autoFocus
                autoComplete="username"
                className={fieldCls}
                placeholder="Your user name"
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </Field>
            <Field icon="lock" label="Password">
              <input
                type={show ? "text" : "password"}
                autoComplete="current-password"
                className={`${fieldCls} pr-11`}
                placeholder="••••••••"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
              <button
                type="button"
                onClick={() => setShow((v) => !v)}
                className="absolute inset-y-0 right-0 flex items-center px-3 text-ink-faint hover:text-ink"
                aria-label={show ? "Hide password" : "Show password"}
                title={show ? "Hide password" : "Show password"}
              >
                <Icon name={show ? "eyeOff" : "eye"} />
              </button>
            </Field>

            {m.error && (
              <div className="rounded-lg border border-critical/50 bg-critical/10 px-3.5 py-2.5 text-sm text-critical" role="alert">
                ✕ {loginError(m.error)}
              </div>
            )}

            <button
              type="submit"
              disabled={!name.trim() || !password || m.isPending}
              className="group flex w-full items-center justify-center gap-2 rounded-lg bg-brand-blue px-4 py-2.5 text-sm font-semibold text-white shadow-glow transition-colors hover:bg-brand-sky disabled:cursor-not-allowed disabled:opacity-50 disabled:shadow-none"
            >
              {m.isPending ? "Signing in…" : "Sign in"}
              {!m.isPending && <Icon name="arrow" className="h-4 w-4 transition-transform group-hover:translate-x-0.5" />}
            </button>
          </form>

          {st?.can_setup && st.configured && (
            <button
              onClick={() => setSetup(true)}
              className="mt-6 flex w-full items-center justify-between rounded-lg border border-line-strong bg-surface-1 px-4 py-3 text-left text-sm transition-colors hover:border-[#465063]"
            >
              <span className="flex items-center gap-3">
                <Icon name="network" className="h-5 w-5 text-brand-sky" />
                <span>
                  <span className="block font-medium">Rig network setup</span>
                  <span className="block text-xs text-ink-faint">
                    This PC {st.workstation_ip} · {st.cameras} camera{st.cameras === 1 ? "" : "s"} saved
                  </span>
                </span>
              </span>
              <Icon name="arrow" className="text-ink-faint" />
            </button>
          )}

          <p className="mt-10 text-center text-xs text-ink-faint">
            Accounts are created by an admin. Forgot your password? Ask the lab admin.
          </p>
        </div>
      </div>
    </div>
  );
}
