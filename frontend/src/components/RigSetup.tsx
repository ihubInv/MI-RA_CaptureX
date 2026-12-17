// Rig setup wizard: 1) the workstation's static IP on the camera switch, 2) find the cameras
// (scan the network, or type an IP), 3) save the camera list. Used on the Rig setup page and,
// on the server machine itself, from the sign-in screen before anyone has logged in.
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, post } from "../api/client";
import type { FoundCamera, NetAdapter, ScanResult, SetupSaveResult, SetupStatus } from "../api/types";
import { Button, ErrorBox, inputCls, td, th } from "./ui";
import { Icon } from "./icons";

type Row = FoundCamera & { include: boolean; id: string; source: "scan" | "ip" | "missing"; was_ip?: string };

const ipRe = /^(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}$/;

function Step({ n, title, done, children, sub }: { n: number; title: string; done?: boolean; sub?: string; children: ReactNode }) {
  return (
    <section className="rounded-xl border border-line bg-surface-1 shadow-card">
      <header className="flex items-center gap-3 border-b border-line px-5 py-3.5">
        <span
          className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-xs font-semibold ${
            done ? "bg-good/15 text-good" : "bg-brand-blue/20 text-brand-sky"
          }`}
        >
          {done ? <Icon name="check" className="h-4 w-4" /> : n}
        </span>
        <div>
          <h2 className="text-sm font-semibold">{title}</h2>
          {sub && <p className="text-xs text-ink-faint">{sub}</p>}
        </div>
      </header>
      <div className="p-5">{children}</div>
    </section>
  );
}

function networkOf(ip: string, mask: string): string {
  const a = ip.split(".").map(Number);
  const m = mask.split(".").map(Number);
  if (a.length !== 4 || m.length !== 4 || a.some(isNaN) || m.some(isNaN)) return "";
  const bits = m.reduce((s, x) => s + x.toString(2).split("1").length - 1, 0);
  return `${a.map((x, i) => x & m[i]).join(".")}/${bits}`;
}

// ---------------------------------------------------------------- step 1
function WorkstationStep({ status }: { status: SetupStatus }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["setup", "interfaces"], queryFn: () => api<{ interfaces: NetAdapter[]; workstation_ip: string | null }>("/api/setup/interfaces") });
  const ifs = q.data?.interfaces || [];
  const [alias, setAlias] = useState("");
  const [ip, setIp] = useState(status.workstation_ip || "192.168.50.100");
  const [mask, setMask] = useState(status.subnet_mask || "255.255.255.0");
  useEffect(() => {
    if (alias || !ifs.length) return;
    const pick = ifs.find((a) => a.is_workstation) || ifs.find((a) => a.status === "Up" && !/wi-?fi|wireless/i.test(a.alias + a.description)) || ifs[0];
    setAlias(pick.alias);
  }, [ifs, alias]);
  const sel = ifs.find((a) => a.alias === alias);
  const already = !!sel && sel.ip === ip && sel.static && sel.mask === mask && status.workstation_ip === ip;
  const m = useMutation({
    mutationFn: () => post<{ applied: boolean; adapter: NetAdapter }>("/api/setup/interface", { alias, ip, subnet_mask: mask }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["setup"] });
    },
  });

  return (
    <Step
      n={1}
      title="This PC on the camera network"
      sub="Plug the switch into this PC, pick that network port and give it a fixed (static) IP."
      done={!!status.workstation_ip && ifs.some((a) => a.is_workstation && a.static)}
    >
      {q.isLoading && <div className="text-sm text-ink-muted">Reading network ports…</div>}
      <ErrorBox error={q.error} />
      <div className="grid gap-3 md:grid-cols-2">
        {ifs.map((a) => {
          const on = a.alias === alias;
          const up = a.status === "Up";
          return (
            <button
              key={a.alias}
              onClick={() => setAlias(a.alias)}
              className={`rounded-lg border px-4 py-3 text-left transition-colors ${
                on ? "border-brand-sky bg-brand-blue/10" : "border-line-strong bg-surface-0 hover:border-[#465063]"
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-medium">{a.alias}</span>
                <span className={`inline-flex items-center gap-1.5 text-xs ${up ? "text-good" : "text-ink-faint"}`}>
                  <span className={`h-1.5 w-1.5 rounded-full ${up ? "bg-good" : "bg-ink-faint"}`} />
                  {up ? `Connected · ${a.speed}` : "Cable not connected"}
                </span>
              </div>
              <div className="mt-0.5 truncate text-xs text-ink-faint">{a.description}</div>
              <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
                <span className="font-mono text-ink">{a.ip || "no IPv4 address"}</span>
                {a.ip && <span className={`rounded px-1.5 py-0.5 ${a.static ? "bg-surface-3 text-ink-muted" : "bg-warning/10 text-warning"}`}>{a.static ? "static" : "automatic (DHCP)"}</span>}
                {a.is_workstation && <span className="rounded bg-brand-blue/20 px-1.5 py-0.5 text-brand-sky">camera network</span>}
              </div>
            </button>
          );
        })}
      </div>

      {sel && (
        <div className="mt-5 flex flex-wrap items-end gap-3">
          <label className="text-xs text-ink-muted">
            <span className="mb-1 block">Static IP of this PC</span>
            <input className={`${inputCls} w-44 font-mono`} value={ip} onChange={(e) => setIp(e.target.value.trim())} />
          </label>
          <label className="text-xs text-ink-muted">
            <span className="mb-1 block">Subnet mask</span>
            <input className={`${inputCls} w-40 font-mono`} value={mask} onChange={(e) => setMask(e.target.value.trim())} />
          </label>
          {already ? (
            <span className="inline-flex items-center gap-1.5 pb-1.5 text-sm text-good">
              <Icon name="check" /> {sel.alias} already has {ip}
            </span>
          ) : (
            <Button kind="primary" disabled={!ipRe.test(ip) || !ipRe.test(mask) || m.isPending} onClick={() => m.mutate()}>
              {m.isPending ? "Waiting for Windows permission…" : `Set ${ip} on ${sel.alias}`}
            </Button>
          )}
        </div>
      )}
      {m.isPending && (
        <p className="mt-3 text-xs text-warning">Windows is asking for administrator permission on this PC's screen — click Yes.</p>
      )}
      {m.data && (
        <p className={`mt-3 text-sm ${m.data.applied ? "text-good" : "text-warning"}`}>
          {m.data.applied ? `✓ ${alias} now has ${ip}. Cameras should use addresses in the same network (e.g. ${ip.split(".").slice(0, 3).join(".")}.2 – .254).` : "◐ The address did not change. Check the adapter in Windows network settings."}
        </p>
      )}
      <div className="mt-3">
        <ErrorBox error={m.error} />
      </div>
    </Step>
  );
}

// ---------------------------------------------------------------- steps 2 + 3
function CamerasStep({ status }: { status: SetupStatus }) {
  const qc = useQueryClient();
  const [network, setNetwork] = useState(() => networkOf(status.workstation_ip || "", status.subnet_mask || "255.255.255.0"));
  useEffect(() => {
    if (status.workstation_ip) setNetwork(networkOf(status.workstation_ip, status.subnet_mask || "255.255.255.0"));
  }, [status.workstation_ip, status.subnet_mask]);
  const [rows, setRows] = useState<Row[]>([]);
  const [scanInfo, setScanInfo] = useState<{ network: string; scanned: number; secs: number } | null>(null);
  const [addIp, setAddIp] = useState("");

  const scan = useMutation({
    mutationFn: async () => {
      const t0 = performance.now();
      const r = await post<ScanResult>("/api/setup/scan", network ? { network } : {});
      return { r, secs: (performance.now() - t0) / 1000 };
    },
    onSuccess: ({ r, secs }) => {
      setScanInfo({ network: r.network, scanned: r.scanned, secs });
      const found: Row[] = r.cameras.map((c) => ({ ...c, include: true, id: c.suggested_id, source: "scan" }));
      const missing: Row[] = r.missing.map((m) => ({
        ip: m.ip, mac: m.mac, product: "—", software: null, camera_number: null, recording: null, known_id: m.id, match: null,
        ip_changed: false, suggested_id: m.id, include: true, id: m.id, source: "missing",
      }));
      setRows([...found, ...missing].sort((a, b) => a.id.localeCompare(b.id, undefined, { numeric: true })));
      save.reset();
    },
  });
  const probe = useMutation({
    mutationFn: (ip: string) => post<FoundCamera>("/api/setup/probe", { ip }),
    onSuccess: (c) => {
      setRows((rs) => {
        const rest = rs.filter((r) => r.ip !== c.ip && !(c.known_id && r.id === c.known_id));
        const taken = new Set(rest.map((r) => r.id));
        let id = c.known_id || c.suggested_id;
        for (let n = 1; taken.has(id); n++) id = `CAM_${String(n).padStart(2, "0")}`;
        return [...rest, { ...c, include: true, id, source: "ip" as const }].sort((a, b) => a.id.localeCompare(b.id, undefined, { numeric: true }));
      });
      setAddIp("");
    },
  });
  const save = useMutation({
    mutationFn: () =>
      api<SetupSaveResult>("/api/setup/cameras", {
        method: "PUT",
        json: { cameras: rows.filter((r) => r.include).map((r) => ({ id: r.id.trim(), ip: r.ip, mac: r.mac, model: r.product !== "—" ? `Blackmagic ${r.product}` : null })) },
      }),
    onSuccess: () => {
      qc.invalidateQueries();
    },
  });

  const found = rows.filter((r) => r.source !== "missing").length;
  const chosen = rows.filter((r) => r.include);
  const dupIds = useMemo(() => {
    const seen = new Map<string, number>();
    chosen.forEach((r) => seen.set(r.id.trim(), (seen.get(r.id.trim()) || 0) + 1));
    return new Set([...seen].filter(([, n]) => n > 1).map(([k]) => k));
  }, [chosen]);
  const firmware = useMemo(() => {
    const f = new Map<string, number>();
    rows.filter((r) => r.software).forEach((r) => f.set(r.software!, (f.get(r.software!) || 0) + 1));
    return [...f];
  }, [rows]);
  const recording = rows.filter((r) => r.recording);
  const setRow = (i: number, patch: Partial<Row>) => setRows((rs) => rs.map((r, j) => (j === i ? { ...r, ...patch } : r)));

  return (
    <>
      <Step n={2} title="Find the cameras" sub="Every camera connected to the switch is found automatically. You can also add one by its IP." done={found > 0}>
        <div className="flex flex-wrap items-end gap-3">
          <label className="text-xs text-ink-muted">
            <span className="mb-1 block">Network to scan</span>
            <input className={`${inputCls} w-48 font-mono`} value={network} onChange={(e) => setNetwork(e.target.value.trim())} placeholder="192.168.50.0/24" />
          </label>
          <Button kind="primary" disabled={scan.isPending || !network} onClick={() => scan.mutate()}>
            <Icon name="search" /> {scan.isPending ? "Scanning…" : rows.length ? "Scan again" : "Scan for cameras"}
          </Button>
          <div className="mx-1 hidden h-8 w-px bg-line md:block" />
          <label className="text-xs text-ink-muted">
            <span className="mb-1 block">Add a camera by IP</span>
            <input
              className={`${inputCls} w-44 font-mono`}
              value={addIp}
              placeholder="192.168.50.18"
              onChange={(e) => setAddIp(e.target.value.trim())}
              onKeyDown={(e) => e.key === "Enter" && ipRe.test(addIp) && probe.mutate(addIp)}
            />
          </label>
          <Button disabled={!ipRe.test(addIp) || probe.isPending} onClick={() => probe.mutate(addIp)}>
            {probe.isPending ? "Detecting…" : "Detect"}
          </Button>
        </div>
        <div className="mt-3 space-y-2">
          <ErrorBox error={scan.error} />
          <ErrorBox error={probe.error} />
        </div>

        {scanInfo && (
          <div className="mt-5 flex flex-wrap items-center gap-x-6 gap-y-2 rounded-lg border border-line bg-surface-0 px-4 py-3">
            <div>
              <span className="text-3xl font-semibold tabular-nums">{found}</span>
              <span className="ml-2 text-sm text-ink-muted">camera{found === 1 ? "" : "s"} connected</span>
            </div>
            <div className="text-xs text-ink-faint">
              {scanInfo.scanned} addresses on {scanInfo.network} checked in {scanInfo.secs.toFixed(1)} s
            </div>
            {firmware.length > 1 && (
              <span className="rounded border border-warning/50 bg-warning/10 px-2 py-0.5 text-xs text-warning" title="Same firmware on every camera avoids differences in behaviour">
                ◐ Mixed firmware: {firmware.map(([v, n]) => `${v} (${n})`).join(", ")}
              </span>
            )}
          </div>
        )}

        {rows.length > 0 && (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr>
                  <th className={th}>Use</th>
                  <th className={th}>Camera ID</th>
                  <th className={th}>IP</th>
                  <th className={th}>MAC (body)</th>
                  <th className={th}>Model</th>
                  <th className={th}>Firmware</th>
                  <th className={th}>Status</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r, i) => (
                  <tr key={`${r.ip}-${r.source}`} className={r.include ? "" : "opacity-45"}>
                    <td className={td}>
                      <input type="checkbox" className="h-4 w-4 accent-[#2f6fe4]" checked={r.include} onChange={(e) => setRow(i, { include: e.target.checked })} />
                    </td>
                    <td className={td}>
                      <input
                        className={`${inputCls} w-28 font-mono ${dupIds.has(r.id.trim()) && r.include ? "border-critical" : ""}`}
                        value={r.id}
                        onChange={(e) => setRow(i, { id: e.target.value })}
                      />
                    </td>
                    <td className={`${td} font-mono`}>{r.ip}</td>
                    <td className={`${td} font-mono text-xs text-ink-muted`}>{r.mac || "—"}</td>
                    <td className={td}>{r.product}</td>
                    <td className={`${td} text-ink-muted`}>{r.software || "—"}</td>
                    <td className={td}>
                      {r.source === "missing" ? (
                        <span className="text-critical" title="In the saved list but did not answer. Check power and cable. Untick to remove it.">✕ Not found</span>
                      ) : r.known_id && r.ip_changed ? (
                        <span className="text-warning">◐ Known as {r.known_id}, IP changed</span>
                      ) : r.known_id ? (
                        <span className="text-good">✓ Known{r.match === "mac" ? " (MAC)" : ""}</span>
                      ) : (
                        <span className="text-brand-sky">+ New{r.source === "ip" ? " (added by IP)" : ""}</span>
                      )}
                      {r.recording && <span className="ml-2 text-critical">● REC</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Step>

      <Step n={3} title="Save the camera list" sub="Writes config/cameras.yaml (the old one is backed up) and starts monitoring the cameras." done={!!save.data}>
        {rows.length === 0 ? (
          <p className="text-sm text-ink-muted">Scan or add cameras first.</p>
        ) : (
          <div className="flex flex-wrap items-center gap-4">
            <Button kind="primary" disabled={!chosen.length || dupIds.size > 0 || recording.length > 0 || save.isPending} onClick={() => save.mutate()}>
              {save.isPending ? "Saving…" : `Save ${chosen.length} camera${chosen.length === 1 ? "" : "s"}`}
            </Button>
            {dupIds.size > 0 && <span className="text-sm text-critical">✕ Camera ID used twice: {[...dupIds].join(", ")}</span>}
            {recording.length > 0 && <span className="text-sm text-critical">✕ Stop recording first ({recording.map((r) => r.id).join(", ")})</span>}
          </div>
        )}
        <div className="mt-3">
          <ErrorBox error={save.error} />
        </div>
        {save.data && (
          <div className="mt-4 rounded-lg border border-good/40 bg-good/10 px-4 py-3 text-sm">
            <div className="font-medium text-good">✓ Saved {save.data.saved} cameras. Monitoring restarted.</div>
            <div className="mt-1 text-ink-muted">
              {save.data.added.length > 0 && <>Added: {save.data.added.join(", ")}. </>}
              {save.data.changed.length > 0 && <>Updated: {save.data.changed.join(", ")}. </>}
              {save.data.removed.length > 0 && <>Removed: {save.data.removed.join(", ")}. </>}
              Previous list backed up as config/backups/{save.data.backup}.
            </div>
          </div>
        )}
      </Step>
    </>
  );
}

export default function RigSetup() {
  const q = useQuery({ queryKey: ["setup", "status"], queryFn: () => api<SetupStatus>("/api/setup/status") });
  if (q.isLoading) return <div className="text-ink-muted">Loading…</div>;
  if (q.error) return <ErrorBox error={q.error} />;
  const s = q.data!;
  if (!s.can_setup)
    return (
      <div className="rounded-xl border border-line bg-surface-1 p-6 text-sm text-ink-muted">
        Rig setup can be opened by an admin, or by anyone working on the server machine itself.
      </div>
    );
  return (
    <div className="space-y-5">
      <WorkstationStep status={s} />
      <CamerasStep status={s} />
    </div>
  );
}
