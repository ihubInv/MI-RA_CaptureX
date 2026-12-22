import { lazy, Suspense, useEffect, useState } from "react";
import { NavLink, Route, Routes, useLocation } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, getToken, setToken } from "./api/client";
import { useLiveEvents } from "./api/live";
import type { Alert, Token } from "./api/types";
import RecordingBanner from "./components/RecordingBanner";
import LoginScreen from "./components/LoginScreen";
import { Icon, type IconName } from "./components/icons";
import OverviewPage from "./pages/Overview";
import CamerasPage from "./pages/Cameras";
import SessionsPage from "./pages/Sessions";
import QCPage from "./pages/QC";
import CalibrationPage from "./pages/Calibration";
import MonitoringPage from "./pages/Monitoring";
import ReportsPage from "./pages/Reports";
import LivePage from "./pages/Live";
import SetupPage from "./pages/Setup";

const RigPage = lazy(() => import("./pages/Rig3D")); // three.js is loaded only on the 3D pages
const SpatialPage = lazy(() => import("./pages/Spatial"));

type NavItem = { to: string; label: string; icon: IconName; admin?: boolean };
const NAV: { group: string; items: NavItem[] }[] = [
  {
    group: "Capture",
    items: [
      { to: "/", label: "Overview", icon: "overview" },
      { to: "/cameras", label: "Cameras", icon: "cameras" },
      { to: "/live", label: "Live view", icon: "live" },
    ],
  },
  {
    group: "Calibration",
    items: [
      { to: "/sessions", label: "Sessions", icon: "sessions" },
      { to: "/calibration", label: "Calibration", icon: "calibration" },
      { to: "/rig", label: "3D rig", icon: "rig" },
      { to: "/spatial", label: "Spatial Synchronization", icon: "spatial" },
    ],
  },
  {
    group: "Health",
    items: [
      { to: "/monitoring", label: "Monitoring", icon: "monitoring" },
      { to: "/reports", label: "Reports", icon: "reports" },
    ],
  },
  {
    group: "System",
    items: [{ to: "/setup", label: "Rig setup", icon: "network", admin: true }],
  },
];

function useAuth(): Token | null {
  const [t, setT] = useState(getToken());
  useEffect(() => {
    const h = () => setT(getToken());
    window.addEventListener("vrcs-auth", h);
    // A token that runs out while the page is open sends the user back to sign-in.
    const iv = window.setInterval(h, 60_000);
    return () => {
      window.removeEventListener("vrcs-auth", h);
      window.clearInterval(iv);
    };
  }, []);
  return t;
}

/** Sticky banner for unacknowledged high-severity alerts (spec 12): shown on every page. */
function AlertBanner() {
  const q = useQuery({ queryKey: ["alerts", "open"], queryFn: () => api<Alert[]>("/api/alerts?open_only=true"), refetchInterval: 60_000 });
  const high = (q.data || []).filter((a) => a.severity === "high");
  if (!high.length) return null;
  return (
    <div className="sticky top-0 z-40 border-b border-critical/50 bg-[#2a1215]/95 px-6 py-2 text-sm backdrop-blur" role="alert">
      <span className="mr-2 font-semibold text-critical">✕ {high.length} high-severity alert{high.length > 1 ? "s" : ""} open</span>
      <span className="text-ink">
        {high[0].camera_id ? `${high[0].camera_id}: ` : ""}
        {high[0].text}
      </span>
      <NavLink to="/monitoring" className="ml-3 font-medium text-accent hover:underline">Review</NavLink>
    </div>
  );
}

function Clock() {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const iv = window.setInterval(() => setNow(new Date()), 1000);
    return () => window.clearInterval(iv);
  }, []);
  return (
    <span className="font-mono text-xs tabular-nums text-ink-muted" title="This PC's clock">
      {now.toLocaleDateString(undefined, { day: "2-digit", month: "short", year: "numeric" })}
      <span className="mx-1.5 text-ink-faint">·</span>
      {now.toLocaleTimeString(undefined, { hour12: false })}
    </span>
  );
}

function Sidebar({ tok }: { tok: Token }) {
  const qc = useQueryClient();
  const signOut = () => {
    setToken(null);
    qc.clear();
  };
  return (
    <aside className="sticky top-0 flex h-screen w-64 shrink-0 flex-col border-r border-line bg-surface-1">
      <div className="border-b border-line px-5 pb-5 pt-6">
        <img src="/mira-wordmark-dark.png" alt="MIRA" className="w-32" />
        <div className="mt-3 text-[15px] font-semibold tracking-tight">
          MI-RA <span className="brand-text">CaptureX</span>
        </div>
        <div className="text-[11px] text-ink-faint">Advanced Multimodal Data Capture</div>
      </div>

      <nav className="flex-1 space-y-6 overflow-y-auto px-3 py-5">
        {NAV.map((g) => ({ ...g, items: g.items.filter((n) => !n.admin || tok.role === "admin") }))
          .filter((g) => g.items.length > 0)
          .map((g) => (
          <div key={g.group}>
            <div className="mb-1.5 px-3 text-[10px] font-semibold uppercase tracking-[0.16em] text-ink-faint">{g.group}</div>
            <div className="space-y-0.5">
              {g.items.map((n) => (
                <NavLink
                  key={n.to}
                  to={n.to}
                  end={n.to === "/"}
                  className={({ isActive }) =>
                    `group relative flex items-center gap-3 rounded-lg px-3 py-2 text-sm transition-colors ${
                      isActive ? "bg-brand-blue/15 font-medium text-ink" : "text-ink-muted hover:bg-surface-2 hover:text-ink"
                    }`
                  }
                >
                  {({ isActive }) => (
                    <>
                      {isActive && <span className="absolute inset-y-1.5 left-0 w-[3px] rounded-r bg-brand-sky" aria-hidden />}
                      <Icon name={n.icon} className={`h-[18px] w-[18px] ${isActive ? "text-brand-sky" : "text-ink-faint group-hover:text-ink-muted"}`} />
                      {n.label}
                    </>
                  )}
                </NavLink>
              ))}
            </div>
          </div>
        ))}
      </nav>

      <div className="border-t border-line p-3">
        <div className="flex items-center gap-3 rounded-lg px-2 py-2">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-gradient-to-br from-brand-orange to-brand-blue text-sm font-semibold uppercase text-white">
            {tok.name.slice(0, 1)}
          </div>
          <div className="min-w-0 flex-1">
            <div className="truncate text-sm font-medium">{tok.name}</div>
            <div className="text-[11px] capitalize text-ink-faint">{tok.role}</div>
          </div>
          <button onClick={signOut} className="rounded-md p-2 text-ink-faint hover:bg-surface-2 hover:text-ink" title="Sign out" aria-label="Sign out">
            <Icon name="logout" />
          </button>
        </div>
      </div>
    </aside>
  );
}

function TopBar({ live }: { live: boolean }) {
  const { pathname } = useLocation();
  const item = NAV.flatMap((g) => g.items.map((i) => ({ ...i, group: g.group }))).find((i) =>
    i.to === "/" ? pathname === "/" : pathname.startsWith(i.to),
  );
  return (
    <div className="flex h-12 items-center justify-between border-b border-line bg-surface-0/80 px-6 backdrop-blur">
      <div className="text-xs text-ink-faint">
        {item ? (
          <>
            {item.group} <span className="mx-1">/</span> <span className="text-ink-muted">{item.label}</span>
          </>
        ) : null}
      </div>
      <div className="flex items-center gap-4">
        <Clock />
        <span
          className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-medium ${
            live ? "border-good/40 bg-good/10 text-good" : "border-critical/50 bg-critical/10 text-critical"
          }`}
          title={live ? "Receiving live updates from the server" : "Live updates lost — reconnecting"}
        >
          <span className={`h-1.5 w-1.5 rounded-full ${live ? "bg-good" : "bg-critical"}`} aria-hidden />
          {live ? "Live" : "Reconnecting"}
        </span>
      </div>
    </div>
  );
}

function Shell({ tok }: { tok: Token }) {
  const live = useLiveEvents();
  return (
    <div className="flex min-h-full">
      <Sidebar tok={tok} />
      <main className="min-w-0 flex-1">
        <TopBar live={live} />
        <RecordingBanner />
        <AlertBanner />
        <div className="mx-auto max-w-[1500px] px-6 py-7">
          <Suspense fallback={<div className="text-ink-muted">Loading…</div>}>
            <Routes>
              <Route path="/" element={<OverviewPage />} />
              <Route path="/cameras" element={<CamerasPage />} />
              <Route path="/live" element={<LivePage />} />
              <Route path="/sessions" element={<SessionsPage />} />
              <Route path="/sessions/:sid/qc" element={<QCPage />} />
              <Route path="/calibration" element={<CalibrationPage />} />
              <Route path="/rig" element={<RigPage />} />
              <Route path="/spatial" element={<SpatialPage />} />
              <Route path="/monitoring" element={<MonitoringPage />} />
              <Route path="/reports" element={<ReportsPage />} />
              <Route path="/setup" element={<SetupPage />} />
              <Route path="*" element={<div className="text-ink-muted">Page not found.</div>} />
            </Routes>
          </Suspense>
        </div>
      </main>
    </div>
  );
}

export default function App() {
  const tok = useAuth();
  return tok ? <Shell tok={tok} /> : <LoginScreen />;
}
