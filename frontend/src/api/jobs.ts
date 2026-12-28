import { apiRequest, ApiErrorDetailPayload } from "./client";

export type AnalysisType = "navigation" | "anomalies" | "multisensor" | "diagnostics";
export type JobType = AnalysisType | "evaluation";
export type JobStatus = "queued" | "running" | "completed" | "failed" | "cancelled";

export interface JobProgress {
  current_stage: string;
  completed_stages: number;
  total_stages: number;
}

export interface JobSubmitRequest {
  dataset_id: string;
  analysis_type: AnalysisType;
  config?: Record<string, unknown>;
}

export interface JobSubmitResponse {
  job_id: string;
  dataset_id: string | null;
  analysis_type: JobType;
  status: JobStatus;
  created_at_utc: string;
  persistent: boolean;
  status_url: string;
  result_url: string;
}

export interface JobStatusResponse {
  job_id: string;
  dataset_id: string | null;
  analysis_type: JobType;
  status: JobStatus;
  created_at_utc: string;
  started_at_utc: string | null;
  completed_at_utc: string | null;
  progress: JobProgress | null;
  error: ApiErrorDetailPayload | null;
  result_available: boolean;
  persistent: boolean;
}

export interface JobResultResponse<TResult = Record<string, unknown>> {
  job_id: string;
  dataset_id: string | null;
  analysis_type: JobType;
  status: "completed";
  created_at_utc: string;
  started_at_utc: string | null;
  completed_at_utc: string | null;
  result: TResult;
}

export interface JobCancelResponse {
  job_id: string;
  dataset_id: string | null;
  analysis_type: JobType;
  status: JobStatus;
  cancelled: boolean;
  created_at_utc: string;
  completed_at_utc: string | null;
  message: string;
}

export function submitAnalysisJob(
  payload: JobSubmitRequest,
  signal?: AbortSignal,
): Promise<JobSubmitResponse> {
  return apiRequest<JobSubmitResponse>("/api/v1/jobs", {
    method: "POST",
    body: payload,
    signal,
  });
}

export function getJobStatus(
  jobId: string,
  signal?: AbortSignal,
): Promise<JobStatusResponse> {
  return apiRequest<JobStatusResponse>(`/api/v1/jobs/${encodeURIComponent(jobId)}`, {
    signal,
  });
}

export function getJobResult<TResult = Record<string, unknown>>(
  jobId: string,
  signal?: AbortSignal,
): Promise<JobResultResponse<TResult>> {
  return apiRequest<JobResultResponse<TResult>>(
    `/api/v1/jobs/${encodeURIComponent(jobId)}/result`,
    { signal },
  );
}

export function cancelJob(
  jobId: string,
  signal?: AbortSignal,
): Promise<JobCancelResponse> {
  return apiRequest<JobCancelResponse>(
    `/api/v1/jobs/${encodeURIComponent(jobId)}/cancel`,
    { method: "POST", signal },
  );
}
