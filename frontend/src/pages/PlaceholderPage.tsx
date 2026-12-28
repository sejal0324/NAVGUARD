import { Activity, ArrowLeft, ArrowRight, Settings } from "lucide-react";
import { Link } from "react-router-dom";

import { JobType } from "../api/jobs";
import { StatusBadge } from "../components/StatusBadge";
import { useNavguard } from "../context/NavguardContext";

export function PlaceholderPage({
  title,
  milestoneNote,
  backendEndpoints,
  description,
  relatedJobType,
  mode,
}: {
  title: string;
  milestoneNote: string;
  backendEndpoints: string[];
  description: string;
  relatedJobType?: JobType;
  mode?: "telemetry" | "settings";
}) {
  const {
    health,
    healthStatus,
    latestResultsByType,
    selectedDatasetId,
    selectedDatasetQuality,
  } = useNavguard();
  const cachedResult = relatedJobType ? latestResultsByType[relatedJobType] : undefined;

  const Icon = mode === "settings" ? Settings : Activity;

  return (
    <div className="space-y-4">
      <section className="rounded border border-[#242d3a] bg-[#0f141b] p-5">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#242d3a] pb-3">
          <div className="flex items-center gap-2.5">
            <Icon className="h-4 w-4 text-[#5b9bd5]" />
            <h2 className="text-sm font-semibold text-[#e6edf3]">{title}</h2>
          </div>
          <StatusBadge tone="neutral">{milestoneNote}</StatusBadge>
        </div>

        <p className="mt-3 text-xs leading-relaxed text-[#c9d1d9]">{description}</p>

        {mode === "settings" && health && (
          <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3 font-mono text-xs">
            <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-3">
              <div className="text-[10px] uppercase text-[#8b949e]">Service &amp; Phase</div>
              <div className="mt-1 text-[#e6edf3]">
                {health.service} v{health.version}
              </div>
              <div className="text-[10px] text-[#74a9d8]">{health.phase}</div>
            </div>
            <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-3">
              <div className="text-[10px] uppercase text-[#8b949e]">
                Upload &amp; Worker Limits
              </div>
              <div className="mt-1 text-[#e6edf3]">
                Max upload: {(health.capabilities.max_upload_bytes / (1024 * 1024)).toFixed(0)} MiB
              </div>
              <div className="text-[10px] text-[#8b949e]">
                Workers: {health.capabilities.job_worker_count} · Queue cap:{" "}
                {health.capabilities.job_max_queue_size}
              </div>
            </div>
            <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-3">
              <div className="text-[10px] uppercase text-[#8b949e]">Security &amp; Scope</div>
              <div className="mt-1 text-[#c9d1d9]">
                Live MAVLink: {health.capabilities.live_mavlink_enabled ? "ON" : "OFF"} · DB:{" "}
                {health.capabilities.database_enabled ? "ON" : "IN-MEMORY"} · Auth:{" "}
                {health.capabilities.auth_enabled ? "ON" : "LOCAL"}
              </div>
            </div>
          </div>
        )}

        {mode === "telemetry" && (
          <div className="mt-4 space-y-3">
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
              <Link
                to="/navigation"
                className="flex items-center justify-between rounded border border-[#242d3a] bg-[#0b0f14] px-3 py-2.5 font-mono text-xs text-[#c9d1d9] hover:border-[#5b9bd5]"
              >
                <span>GPS &amp; Fused Residual Traces</span>
                <ArrowRight className="h-3.5 w-3.5 text-[#74a9d8]" />
              </Link>
              <Link
                to="/analysis"
                className="flex items-center justify-between rounded border border-[#242d3a] bg-[#0b0f14] px-3 py-2.5 font-mono text-xs text-[#c9d1d9] hover:border-[#5b9bd5]"
              >
                <span>3D Replay &amp; Aligned Samples</span>
                <ArrowRight className="h-3.5 w-3.5 text-[#74a9d8]" />
              </Link>
              <Link
                to="/datasets"
                className="flex items-center justify-between rounded border border-[#242d3a] bg-[#0b0f14] px-3 py-2.5 font-mono text-xs text-[#c9d1d9] hover:border-[#5b9bd5]"
              >
                <span>CSV Quality &amp; Stream Audit</span>
                <ArrowRight className="h-3.5 w-3.5 text-[#74a9d8]" />
              </Link>
            </div>

            {selectedDatasetQuality && (
              <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-3 font-mono text-xs text-[#c9d1d9]">
                <div className="text-[10px] uppercase text-[#8b949e]">
                  Audited Message Streams ({selectedDatasetQuality.dataset_id})
                </div>
                <div className="mt-1 text-[#74a9d8]">
                  {selectedDatasetQuality.dataset_summary.supported_message_types_observed.join(
                    ", ",
                  ) || "None"}
                </div>
              </div>
            )}
          </div>
        )}

        <div className="mt-4 rounded border border-[#242d3a] bg-[#0b0f14] p-3">
          <div className="font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
            Backed By Live API Endpoints
          </div>
          <ul className="mt-1.5 space-y-1 font-mono text-xs text-[#74a9d8]">
            {backendEndpoints.map((ep) => (
              <li key={ep}>{ep}</li>
            ))}
          </ul>
        </div>

        {cachedResult && (
          <div className="mt-4 rounded border border-[#235634] bg-[#12261c] p-3 font-mono text-xs text-[#56d364]">
            A background <span className="font-semibold">{cachedResult.jobType}</span>{" "}
            job ({cachedResult.jobId}) completed at {cachedResult.completedAtUtc}
            {cachedResult.datasetId ? ` for dataset ${cachedResult.datasetId}` : ""}.
          </div>
        )}

        <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-[#242d3a] pt-3">
          <span className="font-mono text-[11px] text-[#8b949e]">
            Dataset context: {selectedDatasetId ?? "NONE"} · Backend status:{" "}
            {healthStatus.toUpperCase()}
          </span>
          <Link
            to="/"
            className="inline-flex items-center gap-1.5 rounded border border-[#2c3544] bg-[#161c25] px-3 py-1 font-mono text-xs text-[#c9d1d9] hover:border-[#4c82af]"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            Return to Overview
          </Link>
        </div>
      </section>
    </div>
  );
}
