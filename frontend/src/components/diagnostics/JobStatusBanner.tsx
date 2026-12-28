import { XCircle } from "lucide-react";

import { AnalysisJobState } from "../../hooks/useAnalysisJob";
import { StatusBadge, StatusTone } from "../StatusBadge";

function jobTone(status: string): StatusTone {
  switch (status) {
    case "completed":
      return "healthy";
    case "queued":
    case "running":
      return "info";
    case "cancelled":
      return "warning";
    case "failed":
      return "critical";
    default:
      return "neutral";
  }
}

export interface JobStatusBannerProps {
  jobState: AnalysisJobState;
  onCancel?: () => void;
  title?: string;
}

export function JobStatusBanner({
  jobState,
  onCancel,
  title = "Background Job Execution",
}: JobStatusBannerProps) {
  const { submitResponse, statusResponse, isSubmitting, isPolling, isCancelling, error, cancelNotice } =
    jobState;

  if (!submitResponse && !statusResponse && !isSubmitting && !error && !cancelNotice) {
    return null;
  }

  const jobId = statusResponse?.job_id ?? submitResponse?.job_id ?? null;
  const status = statusResponse?.status ?? submitResponse?.status ?? (isSubmitting ? "submitting" : "unknown");
  const canCancel = Boolean(
    onCancel &&
      statusResponse &&
      (statusResponse.status === "queued" || statusResponse.status === "running"),
  );
  const progress = statusResponse?.progress;

  return (
    <section
      aria-label={title}
      className="rounded border border-[#242d3a] bg-[#0d1117] px-3.5 py-2.5 text-xs"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <span className="font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
            {title}
          </span>
          <StatusBadge tone={jobTone(status)}>{status.toUpperCase()}</StatusBadge>
          {jobId && (
            <span className="font-mono text-[11px] text-[#c9d1d9]">
              Job: <span className="text-[#e6edf3]">{jobId}</span>
            </span>
          )}
          {submitResponse?.created_at_utc && (
            <span className="font-mono text-[11px] text-[#8b949e]">
              Submitted: {submitResponse.created_at_utc}
            </span>
          )}
          {statusResponse?.completed_at_utc && (
            <span className="font-mono text-[11px] text-[#8b949e]">
              Completed: {statusResponse.completed_at_utc}
            </span>
          )}
        </div>

        <div className="flex items-center gap-2">
          {progress && (
            <span className="rounded border border-[#242d3a] bg-[#0f141b] px-2 py-0.5 font-mono text-[11px] text-[#74a9d8]">
              Stage: {progress.current_stage}
              {progress.total_stages > 0
                ? ` (${progress.completed_stages}/${progress.total_stages})`
                : ""}
            </span>
          )}
          {isPolling && !progress && (
            <span className="font-mono text-[11px] text-[#74a9d8]">Polling status...</span>
          )}
          {canCancel && (
            <button
              type="button"
              disabled={isCancelling}
              onClick={onCancel}
              className="inline-flex items-center gap-1 rounded border border-[#5a4218] bg-[#2a2110] px-2.5 py-1 font-mono text-[11px] text-[#e3b341] hover:bg-[#3a2d14] disabled:opacity-50"
            >
              <XCircle className="h-3.5 w-3.5" />
              {isCancelling ? "Cancelling..." : "Cancel Job"}
            </button>
          )}
        </div>
      </div>

      {cancelNotice && (
        <div className="mt-2 font-mono text-[11px] text-[#e3b341]">{cancelNotice}</div>
      )}

      {error && (
        <div
          role="alert"
          className="mt-2 rounded border border-[#6e2c2a] bg-[#241314] px-2.5 py-1.5 font-mono text-[11px] text-[#ff7b72]"
        >
          {error.code}: {error.message}
        </div>
      )}
    </section>
  );
}
