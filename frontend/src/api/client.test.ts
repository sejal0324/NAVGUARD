import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiClientError, apiRequest, getApiBaseUrl } from "./client";

describe("API client", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("uses http://127.0.0.1:8000 as default API base URL and parses JSON", async () => {
    expect(getApiBaseUrl()).toBe("http://127.0.0.1:8000");

    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ status: "ok" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const data = await apiRequest<{ status: string }>("/api/v1/health");
    expect(data.status).toBe("ok");
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/api/v1/health",
      expect.objectContaining({ method: "GET" }),
    );
  });

  it("parses structured backend error envelopes into ApiClientError", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          error: {
            code: "SCHEMA_VALIDATION_ERROR",
            message: "Unsupported CSV header",
            details: { missing_columns: ["gps_fix_type"] },
          },
        }),
        { status: 422, headers: { "Content-Type": "application/json" } },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    await expect(apiRequest("/api/v1/datasets/upload", { method: "POST" })).rejects.toMatchObject({
      name: "ApiClientError",
      status: 422,
      code: "SCHEMA_VALIDATION_ERROR",
      message: "Unsupported CSV header",
      details: { missing_columns: ["gps_fix_type"] },
    });
  });

  it("handles network failures and request timeouts cleanly", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    await expect(apiRequest("/api/v1/health")).rejects.toMatchObject({
      code: "NETWORK_ERROR",
      isNetworkError: true,
    });

    vi.useFakeTimers();
    const pendingFetch = vi.fn((_url: string, init?: RequestInit) => {
      return new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => {
          reject(new DOMException("Aborted", "AbortError"));
        });
      });
    });
    vi.stubGlobal("fetch", pendingFetch);

    const reqPromise = apiRequest("/api/v1/health", { timeoutMs: 250 });
    const rejectionAssertion = expect(reqPromise).rejects.toBeInstanceOf(ApiClientError);
    await vi.advanceTimersByTimeAsync(300);
    await rejectionAssertion;
    await expect(reqPromise).rejects.toMatchObject({
      code: "REQUEST_TIMEOUT",
      isTimeout: true,
    });
  });
});
