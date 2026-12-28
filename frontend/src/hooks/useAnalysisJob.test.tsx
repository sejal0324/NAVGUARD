import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import * as jobsApi from "../api/jobs";
import { useAnalysisJob } from "./useAnalysisJob";

describe("useAnalysisJob", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it("submits once, polls discrete stage progress, fetches result, and stops at completion", async () => {
    vi.useFakeTimers();

    const submitSpy = vi.spyOn(jobsApi, "submitAnalysisJob").mockResolvedValue({
      job_id: "job-123",
      dataset_id: "ds-1",
      analysis_type: "navigation",
      status: "queued",
      created_at_utc: "2026-12-08T12:00:00Z",
      persistent: false,
      status_url: "/api/v1/jobs/job-123",
      result_url: "/api/v1/jobs/job-123/result",
    });

    const statusSpy = vi
      .spyOn(jobsApi, "getJobStatus")
      .mockResolvedValueOnce({
        job_id: "job-123",
        dataset_id: "ds-1",
        analysis_type: "navigation",
        status: "running",
        created_at_utc: "2026-12-08T12:00:00Z",
        started_at_utc: "2026-12-08T12:00:01Z",
        completed_at_utc: null,
        progress: {
          current_stage: "extracting_gps_features",
          completed_stages: 1,
          total_stages: 2,
        },
        error: null,
        result_available: false,
        persistent: false,
      })
      .mockResolvedValueOnce({
        job_id: "job-123",
        dataset_id: "ds-1",
        analysis_type: "navigation",
        status: "completed",
        created_at_utc: "2026-12-08T12:00:00Z",
        started_at_utc: "2026-12-08T12:00:01Z",
        completed_at_utc: "2026-12-08T12:00:02Z",
        progress: {
          current_stage: "completed",
          completed_stages: 2,
          total_stages: 2,
        },
        error: null,
        result_available: true,
        persistent: false,
      });

    const resultSpy = vi.spyOn(jobsApi, "getJobResult").mockResolvedValue({
      job_id: "job-123",
      dataset_id: "ds-1",
      analysis_type: "navigation",
      status: "completed",
      created_at_utc: "2026-12-08T12:00:00Z",
      started_at_utc: "2026-12-08T12:00:01Z",
      completed_at_utc: "2026-12-08T12:00:02Z",
      result: { dataset_id: "ds-1", summary: { aligned_gps_rows: 10 } },
    });

    const { result } = renderHook(() => useAnalysisJob({ pollIntervalMs: 100 }));

    // Trigger rapid duplicate submission while submit promise resolves -> only 1 call
    let deferredResolve!: (val: jobsApi.JobSubmitResponse) => void;
    submitSpy.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          deferredResolve = resolve;
        }),
    );

    await act(async () => {
      const p1 = result.current.submitDatasetAnalysis("ds-1", "navigation");
      const p2 = result.current.submitDatasetAnalysis("ds-1", "navigation");
      deferredResolve({
        job_id: "job-123",
        dataset_id: "ds-1",
        analysis_type: "navigation",
        status: "queued",
        created_at_utc: "2026-12-08T12:00:00Z",
        persistent: false,
        status_url: "/api/v1/jobs/job-123",
        result_url: "/api/v1/jobs/job-123/result",
      });
      await Promise.all([p1, p2]);
    });

    expect(submitSpy).toHaveBeenCalledTimes(1);
    expect(result.current.state.isPolling).toBe(true);

    // 1st poll -> running
    await act(async () => {
      await vi.advanceTimersByTimeAsync(110);
    });
    expect(result.current.state.statusResponse?.status).toBe("running");
    expect(result.current.state.statusResponse?.progress?.current_stage).toBe(
      "extracting_gps_features",
    );

    // 2nd poll -> completed + result retrieved
    await act(async () => {
      await vi.advanceTimersByTimeAsync(110);
    });
    expect(result.current.state.statusResponse?.status).toBe("completed");
    expect(result.current.state.isPolling).toBe(false);
    expect(result.current.state.resultResponse?.result).toEqual({
      dataset_id: "ds-1",
      summary: { aligned_gps_rows: 10 },
    });
    expect(resultSpy).toHaveBeenCalledTimes(1);

    // Further timer advancement causes zero additional polls
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(statusSpy).toHaveBeenCalledTimes(2);
  });

  it("handles terminal failed jobs and stops polling on component unmount", async () => {
    vi.useFakeTimers();

    vi.spyOn(jobsApi, "submitAnalysisJob").mockResolvedValue({
      job_id: "job-fail",
      dataset_id: "ds-1",
      analysis_type: "anomalies",
      status: "queued",
      created_at_utc: "2026-12-08T12:00:00Z",
      persistent: false,
      status_url: "/api/v1/jobs/job-fail",
      result_url: "/api/v1/jobs/job-fail/result",
    });

    const statusSpy = vi.spyOn(jobsApi, "getJobStatus").mockResolvedValue({
      job_id: "job-fail",
      dataset_id: "ds-1",
      analysis_type: "anomalies",
      status: "failed",
      created_at_utc: "2026-12-08T12:00:00Z",
      started_at_utc: "2026-12-08T12:00:01Z",
      completed_at_utc: "2026-12-08T12:00:02Z",
      progress: null,
      error: {
        code: "ANOMALY_DETECTION_ERROR",
        message: "Failed threshold validation",
        details: {},
      },
      result_available: false,
      persistent: false,
    });

    const { result, unmount } = renderHook(() => useAnalysisJob({ pollIntervalMs: 100 }));

    await act(async () => {
      await result.current.submitDatasetAnalysis("ds-1", "anomalies");
    });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(110);
    });
    expect(result.current.state.statusResponse?.status).toBe("failed");
    expect(result.current.state.isPolling).toBe(false);
    expect(result.current.state.error?.code).toBe("ANOMALY_DETECTION_ERROR");

    // Verify unmount cleans up polling on an active queued job
    vi.spyOn(jobsApi, "submitAnalysisJob").mockResolvedValueOnce({
      job_id: "job-unmount",
      dataset_id: "ds-1",
      analysis_type: "navigation",
      status: "queued",
      created_at_utc: "2026-12-08T12:00:00Z",
      persistent: false,
      status_url: "/api/v1/jobs/job-unmount",
      result_url: "/api/v1/jobs/job-unmount/result",
    });
    await act(async () => {
      await result.current.submitDatasetAnalysis("ds-1", "navigation");
    });
    const callsBeforeUnmount = statusSpy.mock.calls.length;
    unmount();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(statusSpy.mock.calls.length).toBe(callsBeforeUnmount);
  });
});
