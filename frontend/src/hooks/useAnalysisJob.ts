import { useCallback, useEffect, useRef, useState } from "react";

import { ApiClientError, ApiErrorDetailPayload } from "../api/client";
import { EvaluationRunRequest, submitEvaluationRun } from "../api/evaluation";
import {
  AnalysisType,
  cancelJob,
  getJobResult,
  getJobStatus,
  JobResultResponse,
  JobStatusResponse,
  JobSubmitResponse,
  JobType,
  submitAnalysisJob,
} from "../api/jobs";

const DEFAULT_POLL_INTERVAL_MS = 750;
const TERMINAL_STATUSES = new Set(["completed", "failed", "cancelled"]);

export interface AnalysisJobState {
  jobType: JobType | null;
  datasetId: string | null;
  submitResponse: JobSubmitResponse | null;
  statusResponse: JobStatusResponse | null;
  resultResponse: JobResultResponse | null;
  isSubmitting: boolean;
  isPolling: boolean;
  isCancelling: boolean;
  error: ApiErrorDetailPayload | null;
  cancelNotice: string | null;
}

export interface UseAnalysisJobOptions {
  pollIntervalMs?: number;
  onCompleted?: (result: JobResultResponse) => void;
}

const INITIAL_STATE: AnalysisJobState = {
  jobType: null,
  datasetId: null,
  submitResponse: null,
  statusResponse: null,
  resultResponse: null,
  isSubmitting: false,
  isPolling: false,
  isCancelling: false,
  error: null,
  cancelNotice: null,
};

function toErrorDetail(err: unknown): ApiErrorDetailPayload {
  if (err instanceof ApiClientError) {
    return {
      code: err.code,
      message: err.message,
      details: err.details,
    };
  }
  return {
    code: "CLIENT_ERROR",
    message: err instanceof Error ? err.message : "Unexpected client error.",
    details: {},
  };
}

export function useAnalysisJob(options: UseAnalysisJobOptions = {}) {
  const pollIntervalMs = options.pollIntervalMs ?? DEFAULT_POLL_INTERVAL_MS;
  const onCompletedRef = useRef(options.onCompleted);
  onCompletedRef.current = options.onCompleted;

  const [state, setState] = useState<AnalysisJobState>(INITIAL_STATE);

  const mountedRef = useRef(true);
  const submitLockRef = useRef(false);
  const activeJobIdRef = useRef<string | null>(null);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pollAbortRef = useRef<AbortController | null>(null);

  const clearScheduledPoll = useCallback(() => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    if (pollAbortRef.current !== null) {
      pollAbortRef.current.abort();
      pollAbortRef.current = null;
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      activeJobIdRef.current = null;
      submitLockRef.current = false;
      clearScheduledPoll();
    };
  }, [clearScheduledPoll]);

  const pollOnce = useCallback(
    async (jobId: string) => {
      if (!mountedRef.current || activeJobIdRef.current !== jobId) {
        return;
      }

      const controller = new AbortController();
      pollAbortRef.current = controller;

      try {
        const statusResp = await getJobStatus(jobId, controller.signal);
        if (!mountedRef.current || activeJobIdRef.current !== jobId) {
          return;
        }

        if (!TERMINAL_STATUSES.has(statusResp.status)) {
          setState((prev) => ({
            ...prev,
            statusResponse: statusResp,
            isPolling: true,
          }));
          timerRef.current = setTimeout(() => {
            void pollOnce(jobId);
          }, pollIntervalMs);
          return;
        }

        if (statusResp.status === "completed") {
          const resultResp = await getJobResult(jobId, controller.signal);
          if (!mountedRef.current || activeJobIdRef.current !== jobId) {
            return;
          }
          setState((prev) => ({
            ...prev,
            statusResponse: statusResp,
            resultResponse: resultResp,
            isPolling: false,
            error: null,
          }));
          onCompletedRef.current?.(resultResp);
          return;
        }

        const terminalError =
          statusResp.error ?? {
            code: statusResp.status === "cancelled" ? "JOB_CANCELLED" : "JOB_FAILED",
            message:
              statusResp.status === "cancelled"
                ? "Job was cancelled before completion."
                : "Job execution failed.",
            details: {},
          };

        setState((prev) => ({
          ...prev,
          statusResponse: statusResp,
          isPolling: false,
          error: terminalError,
        }));
      } catch (err) {
        if (!mountedRef.current || activeJobIdRef.current !== jobId) {
          return;
        }
        if (err instanceof ApiClientError && err.code === "REQUEST_ABORTED") {
          return;
        }
        setState((prev) => ({
          ...prev,
          isPolling: false,
          error: toErrorDetail(err),
        }));
      }
    },
    [pollIntervalMs],
  );

  const startPollingJob = useCallback(
    (submitResp: JobSubmitResponse) => {
      clearScheduledPoll();
      activeJobIdRef.current = submitResp.job_id;
      setState({
        jobType: submitResp.analysis_type,
        datasetId: submitResp.dataset_id,
        submitResponse: submitResp,
        statusResponse: {
          job_id: submitResp.job_id,
          dataset_id: submitResp.dataset_id,
          analysis_type: submitResp.analysis_type,
          status: submitResp.status,
          created_at_utc: submitResp.created_at_utc,
          started_at_utc: null,
          completed_at_utc: null,
          progress: null,
          error: null,
          result_available: false,
          persistent: submitResp.persistent,
        },
        resultResponse: null,
        isSubmitting: false,
        isPolling: true,
        isCancelling: false,
        error: null,
        cancelNotice: null,
      });

      timerRef.current = setTimeout(() => {
        void pollOnce(submitResp.job_id);
      }, pollIntervalMs);
    },
    [clearScheduledPoll, pollIntervalMs, pollOnce],
  );

  const submitDatasetAnalysis = useCallback(
    async (
      datasetId: string,
      analysisType: AnalysisType,
      config: Record<string, unknown> = {},
    ): Promise<JobSubmitResponse | null> => {
      if (submitLockRef.current) {
        return null;
      }
      submitLockRef.current = true;
      clearScheduledPoll();
      activeJobIdRef.current = null;

      setState((prev) => ({
        ...prev,
        jobType: analysisType,
        datasetId,
        submitResponse: null,
        statusResponse: null,
        resultResponse: null,
        isSubmitting: true,
        isPolling: false,
        isCancelling: false,
        error: null,
        cancelNotice: null,
      }));

      try {
        const submitResp = await submitAnalysisJob({
          dataset_id: datasetId,
          analysis_type: analysisType,
          config,
        });
        if (!mountedRef.current) {
          return null;
        }
        startPollingJob(submitResp);
        return submitResp;
      } catch (err) {
        if (!mountedRef.current) {
          return null;
        }
        setState((prev) => ({
          ...prev,
          isSubmitting: false,
          isPolling: false,
          error: toErrorDetail(err),
        }));
        return null;
      } finally {
        submitLockRef.current = false;
      }
    },
    [clearScheduledPoll, startPollingJob],
  );

  const submitEvaluation = useCallback(
    async (request: EvaluationRunRequest = {}): Promise<JobSubmitResponse | null> => {
      if (submitLockRef.current) {
        return null;
      }
      submitLockRef.current = true;
      clearScheduledPoll();
      activeJobIdRef.current = null;

      setState((prev) => ({
        ...prev,
        jobType: "evaluation",
        datasetId: null,
        submitResponse: null,
        statusResponse: null,
        resultResponse: null,
        isSubmitting: true,
        isPolling: false,
        isCancelling: false,
        error: null,
        cancelNotice: null,
      }));

      try {
        const submitResp = await submitEvaluationRun(request);
        if (!mountedRef.current) {
          return null;
        }
        startPollingJob(submitResp);
        return submitResp;
      } catch (err) {
        if (!mountedRef.current) {
          return null;
        }
        setState((prev) => ({
          ...prev,
          isSubmitting: false,
          isPolling: false,
          error: toErrorDetail(err),
        }));
        return null;
      } finally {
        submitLockRef.current = false;
      }
    },
    [clearScheduledPoll, startPollingJob],
  );

  const requestCancel = useCallback(async () => {
    const jobId = activeJobIdRef.current;
    if (!jobId) {
      return;
    }
    setState((prev) => ({ ...prev, isCancelling: true, cancelNotice: null }));
    try {
      const resp = await cancelJob(jobId);
      if (!mountedRef.current || activeJobIdRef.current !== jobId) {
        return;
      }
      if (resp.cancelled && resp.status === "cancelled") {
        clearScheduledPoll();
        setState((prev) => ({
          ...prev,
          isCancelling: false,
          isPolling: false,
          cancelNotice: resp.message,
          statusResponse: prev.statusResponse
            ? {
                ...prev.statusResponse,
                status: "cancelled",
                completed_at_utc: resp.completed_at_utc,
              }
            : prev.statusResponse,
        }));
      } else {
        setState((prev) => ({
          ...prev,
          isCancelling: false,
          cancelNotice: resp.message,
        }));
      }
    } catch (err) {
      if (!mountedRef.current || activeJobIdRef.current !== jobId) {
        return;
      }
      const detail = toErrorDetail(err);
      setState((prev) => ({
        ...prev,
        isCancelling: false,
        cancelNotice: detail.message,
      }));
    }
  }, [clearScheduledPoll]);

  const resetJob = useCallback(() => {
    clearScheduledPoll();
    activeJobIdRef.current = null;
    submitLockRef.current = false;
    setState(INITIAL_STATE);
  }, [clearScheduledPoll]);

  return {
    state,
    submitDatasetAnalysis,
    submitEvaluation,
    requestCancel,
    resetJob,
  };
}
