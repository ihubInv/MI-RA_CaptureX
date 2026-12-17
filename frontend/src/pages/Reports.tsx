import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { ProfileSummary } from "../api/types";
import { ver, Card, Empty, ErrorBox, fmt, PageTitle, td, th, when } from "../components/ui";

export default function ReportsPage() {
  const q = useQuery({ queryKey: ["profiles"], queryFn: () => api<ProfileSummary[]>("/api/profiles") });
  const rigs = (q.data || []).filter((p) => p.kind === "rig");
  const link = "text-accent hover:underline";
  return (
    <div>
      <PageTitle title="Reports & exports" sub="Calibration reports (FR-28) and profile exports for reconstruction (FR-29)" />
      <ErrorBox error={q.error} />
      <Card>
        {rigs.length === 0 ? <Empty>No rig profiles yet.</Empty> : (
          <table className="w-full text-sm">
            <thead><tr>{["Version", "Status", "Approved", "Mean / p95 px", "Scale mm", "Report", "Export"].map((h) => <th key={h} className={th}>{h}</th>)}</tr></thead>
            <tbody>
              {rigs.map((p) => (
                <tr key={p.id} className="border-t border-line">
                  <td className={`${td} font-semibold`}>{ver(p.rig_version)}</td>
                  <td className={td}>{p.status}</td>
                  <td className={td}>{p.approved_by ? `${p.approved_by} · ${when(p.approved_at)}` : "—"}</td>
                  <td className={td}>{fmt(p.mean_reproj_px, 3)} / {fmt(p.p95_reproj_px, 3)}</td>
                  <td className={td}>{fmt(p.scale_error_mm, 2)}</td>
                  <td className={`${td} space-x-3`}><a className={link} href={`/api/reports/${p.id}.pdf`}>PDF</a><a className={link} href={`/api/reports/${p.id}.json`}>JSON</a></td>
                  <td className={`${td} space-x-3`}>
                    <a className={link} href={`/api/profiles/${p.id}/export?format=json`}>rig.json</a>
                    <a className={link} href={`/api/profiles/${p.id}/export?format=opencv`}>OpenCV YAML</a>
                    <a className={link} href={`/api/profiles/${p.id}/export?format=colmap`}>COLMAP</a>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <p className="mt-3 text-xs text-ink-faint">Exports carry the version and status; use approved profiles for reconstruction. COLMAP uses FULL_OPENCV and pixel-centre conversion.</p>
      </Card>
    </div>
  );
}
