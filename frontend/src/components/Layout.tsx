import {
  Activity,
  AlertTriangle,
  BarChart3,
  Compass,
  Database,
  FileText,
  FlaskConical,
  LayoutDashboard,
  PanelLeftClose,
  PanelLeftOpen,
  Radar,
  Radio,
  RefreshCw,
  Settings,
  ShieldAlert,
} from "lucide-react";
import { useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router-dom";

import { useNavguard } from "../context/NavguardContext";
import { StatusBadge } from "./StatusBadge";

interface NavItem {
  label: string;
  to: string;
  icon: typeof LayoutDashboard;
  group: "workstation" | "analysis" | "validation" | "system";
}

export const NAV_ITEMS: readonly NavItem[] = [
  { label: "Overview", to: "/", icon: LayoutDashboard, group: "workstation" },
  { label: "Live Monitoring", to: "/live", icon: Radio, group: "workstation" },
  { label: "Datasets", to: "/datasets", icon: Database, group: "workstation" },
  { label: "Telemetry", to: "/telemetry", icon: Activity, group: "workstation" },
  { label: "Navigation Integrity", to: "/navigation", icon: Compass, group: "analysis" },
  { label: "Anomaly Diagnostics", to: "/anomalies", icon: AlertTriangle, group: "analysis" },
  { label: "Flight Analysis", to: "/analysis", icon: ShieldAlert, group: "analysis" },
  { label: "Experiments", to: "/experiments", icon: FlaskConical, group: "validation" },
  { label: "Evaluation", to: "/evaluation", icon: BarChart3, group: "validation" },
  { label: "Reports", to: "/reports", icon: FileText, group: "validation" },
  { label: "Settings", to: "/settings", icon: Settings, group: "system" },
];

const NAV_GROUPS: ReadonlyArray<{ id: NavItem["group"]; label: string }> = [
  { id: "workstation", label: "Workstation" },
  { id: "analysis", label: "Integrity & Replay" },
  { id: "validation", label: "Validation & Reports" },
  { id: "system", label: "System" },
];

function NavguardLogo({ collapsed }: { collapsed: boolean }) {
  return (
    <div className="flex items-center gap-2.5 overflow-hidden">
      <svg
        viewBox="0 0 28 28"
        className="h-6 w-6 shrink-0 text-[#5b9bd5]"
        fill="none"
        aria-hidden="true"
      >
        <rect
          x="1.5"
          y="1.5"
          width="25"
          height="25"
          rx="3"
          stroke="currentColor"
          strokeWidth="1.5"
        />
        <circle cx="14" cy="14" r="6" stroke="currentColor" strokeWidth="1.4" />
        <path
          d="M14 4v4M14 20v4M4 14h4M20 14h4M14 10l3 6-3-1.5L11 16l3-6z"
          stroke="#e6edf3"
          strokeWidth="1.3"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </svg>
      {!collapsed && (
        <div className="min-w-0">
          <div className="font-mono text-xs font-semibold tracking-[0.16em] text-[#e6edf3]">
            NAVGUARD
          </div>
          <div className="truncate font-mono text-[9px] uppercase tracking-wider text-[#6e7681]">
            Flight Diagnostics
          </div>
        </div>
      )}
    </div>
  );
}

export function Layout() {
  const [collapsed, setCollapsed] = useState(false);
  const location = useLocation();
  const {
    health,
    healthStatus,
    refreshHealth,
    datasetList,
    selectedDatasetId,
    selectedDatasetDetail,
  } = useNavguard();

  const currentNav =
    NAV_ITEMS.find((item) =>
      item.to === "/"
        ? location.pathname === "/"
        : location.pathname.startsWith(item.to),
    ) ?? NAV_ITEMS[0];

  const selectedSummary = datasetList?.datasets.find(
    (d) => d.dataset_id === selectedDatasetId,
  );

  const apiTone =
    healthStatus === "connected"
      ? "healthy"
      : healthStatus === "checking"
        ? "info"
        : "critical";

  const apiLabel =
    healthStatus === "connected"
      ? "API CONNECTED"
      : healthStatus === "checking"
        ? "API CHECKING"
        : "API DISCONNECTED";

  return (
    <div className="flex min-h-screen bg-[#0b0f14] text-[#e6edf3]">
      <aside
        aria-label="Primary navigation"
        className={`flex shrink-0 flex-col border-r border-[#242d3a] bg-[#0f141b] transition-[width] duration-150 ${
          collapsed ? "w-14" : "w-56"
        }`}
      >
        <div className="flex h-12 items-center justify-between border-b border-[#242d3a] px-2.5">
          <NavguardLogo collapsed={collapsed} />
          <button
            type="button"
            onClick={() => setCollapsed((prev) => !prev)}
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            aria-expanded={!collapsed}
            className="rounded border border-transparent p-1 text-[#8b949e] hover:border-[#2c3544] hover:bg-[#161c25] hover:text-[#e6edf3] focus:outline-none focus-visible:ring-2 focus-visible:ring-[#5b9bd5]"
          >
            {collapsed ? (
              <PanelLeftOpen className="h-4 w-4" />
            ) : (
              <PanelLeftClose className="h-4 w-4" />
            )}
          </button>
        </div>

        <nav className="flex-1 space-y-3 overflow-y-auto px-2 py-2.5">
          {NAV_GROUPS.map((group) => {
            const groupItems = NAV_ITEMS.filter((item) => item.group === group.id);
            return (
              <div key={group.id} className="space-y-0.5">
                {!collapsed && (
                  <div className="px-2 pb-1 font-mono text-[9px] font-semibold uppercase tracking-[0.12em] text-[#6e7681]">
                    {group.label}
                  </div>
                )}
                {groupItems.map((item) => {
                  const Icon = item.icon;
                  return (
                    <NavLink
                      key={item.to}
                      to={item.to}
                      end={item.to === "/"}
                      title={collapsed ? item.label : undefined}
                      className={({ isActive }) =>
                        `group flex items-center gap-2.5 rounded border-l-2 px-2 py-1.5 text-xs font-medium transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-[#5b9bd5] ${
                          collapsed ? "justify-center border-l-0" : ""
                        } ${
                          isActive
                            ? "border-[#5b9bd5] bg-[#161e29] text-[#e6edf3]"
                            : "border-transparent text-[#8b949e] hover:bg-[#141a22] hover:text-[#c9d1d9]"
                        }`
                      }
                    >
                      <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                      {!collapsed && <span className="truncate">{item.label}</span>}
                    </NavLink>
                  );
                })}
              </div>
            );
          })}
        </nav>

        <div className="border-t border-[#242d3a] p-2.5">
          {!collapsed ? (
            <div className="space-y-1.5">
              <div className="flex items-center justify-between">
                <span className="font-mono text-[9px] uppercase tracking-wider text-[#6e7681]">
                  Backend Service
                </span>
                <button
                  type="button"
                  onClick={() => void refreshHealth()}
                  aria-label="Retry backend health check"
                  title="Refresh backend status"
                  className="rounded p-1 text-[#8b949e] hover:bg-[#161c25] hover:text-[#e6edf3]"
                >
                  <RefreshCw className="h-3 w-3" />
                </button>
              </div>
              <StatusBadge tone={apiTone}>{apiLabel}</StatusBadge>
              <div className="truncate font-mono text-[10px] text-[#8b949e]" title={health?.phase}>
                {health ? `${health.service} · v${health.version}` : "Awaiting /api/v1/health"}
              </div>
            </div>
          ) : (
            <div className="flex justify-center" title={apiLabel}>
              <Radar
                className={`h-4 w-4 ${
                  healthStatus === "connected"
                    ? "text-[#56d364]"
                    : healthStatus === "checking"
                      ? "text-[#74a9d8]"
                      : "text-[#ff7b72]"
                }`}
              />
            </div>
          )}
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex flex-wrap items-center justify-between gap-2.5 border-b border-[#242d3a] bg-[#0f141b] px-4 py-2.5 sm:px-5">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <h1 className="text-sm font-semibold tracking-tight text-[#e6edf3] sm:text-base">
              {currentNav.label}
            </h1>
            {location.pathname.startsWith("/live") ? (
              <StatusBadge tone="info">LIVE MONITORING / READ-ONLY PX4</StatusBadge>
            ) : (
              <StatusBadge tone="neutral">OFFLINE / PX4 SITL ANALYSIS</StatusBadge>
            )}
            <StatusBadge
              tone={health?.capabilities.live_mavlink_enabled ? "healthy" : "neutral"}
            >
              {health === null
                ? "LIVE MAVLINK: CHECKING"
                : health.capabilities.live_mavlink_enabled
                  ? "LIVE MAVLINK: ENABLED"
                  : "LIVE MAVLINK: DISABLED"}
            </StatusBadge>
          </div>

          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <div
              className="flex max-w-[300px] items-center gap-2 rounded border border-[#242d3a] bg-[#0b0f14] px-2.5 py-1"
              title={selectedDatasetId ?? "No dataset selected"}
            >
              <span className="shrink-0 font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
                Dataset
              </span>
              {selectedDatasetId ? (
                <span className="truncate font-mono text-xs text-[#e6edf3]">
                  {selectedDatasetId}
                  {(selectedDatasetDetail?.schema_version ||
                    selectedSummary?.schema_version) && (
                    <span className="ml-1.5 text-[#74a9d8]">
                      [
                      {selectedDatasetDetail?.schema_version ??
                        selectedSummary?.schema_version}
                      ]
                    </span>
                  )}
                </span>
              ) : (
                <span className="font-mono text-xs text-[#8b949e]">
                  NONE SELECTED
                </span>
              )}
            </div>

            <StatusBadge tone={apiTone}>{apiLabel}</StatusBadge>
          </div>
        </header>

        <main className="flex-1 overflow-y-auto px-4 py-4 sm:px-5">
          <div className="mx-auto w-full max-w-[1600px]">{<Outlet />}</div>
        </main>
      </div>
    </div>
  );
}
