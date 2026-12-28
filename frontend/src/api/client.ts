/** Centralized HTTP client for the NAVGUARD FastAPI backend. */

const DEFAULT_API_BASE_URL = "http://127.0.0.1:8000";
const DEFAULT_TIMEOUT_MS = 15_000;

export interface ApiErrorDetailPayload {
  code: string;
  message: string;
  details: Record<string, unknown>;
}

export class ApiClientError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown>;
  readonly isTimeout: boolean;
  readonly isNetworkError: boolean;

  constructor(params: {
    message: string;
    status?: number;
    code?: string;
    details?: Record<string, unknown>;
    isTimeout?: boolean;
    isNetworkError?: boolean;
  }) {
    super(params.message);
    this.name = "ApiClientError";
    this.status = params.status ?? 0;
    this.code = params.code ?? "API_ERROR";
    this.details = params.details ?? {};
    this.isTimeout = Boolean(params.isTimeout);
    this.isNetworkError = Boolean(params.isNetworkError);
  }
}

export function getApiBaseUrl(): string {
  const configured = import.meta.env.VITE_API_BASE_URL;
  const base =
    typeof configured === "string" && configured.trim().length > 0
      ? configured.trim()
      : DEFAULT_API_BASE_URL;
  return base.replace(/\/+$/, "");
}

export function getDefaultTimeoutMs(): number {
  const raw = import.meta.env.VITE_API_TIMEOUT_MS;
  const parsed = Number(raw);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : DEFAULT_TIMEOUT_MS;
}

export interface ApiRequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  timeoutMs?: number;
  signal?: AbortSignal;
  headers?: Record<string, string>;
}

function linkAbortSignals(
  externalSignal: AbortSignal | undefined,
  controller: AbortController,
): () => void {
  if (!externalSignal) {
    return () => {};
  }
  if (externalSignal.aborted) {
    controller.abort(externalSignal.reason);
    return () => {};
  }
  const onAbort = () => controller.abort(externalSignal.reason);
  externalSignal.addEventListener("abort", onAbort, { once: true });
  return () => externalSignal.removeEventListener("abort", onAbort);
}

export async function apiRequest<T>(
  path: string,
  options: ApiRequestOptions = {},
): Promise<T> {
  const baseUrl = getApiBaseUrl();
  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  const url = `${baseUrl}${normalizedPath}`;
  const timeoutMs = options.timeoutMs ?? getDefaultTimeoutMs();

  const controller = new AbortController();
  let timedOut = false;
  const timeoutId = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  const unlink = linkAbortSignals(options.signal, controller);

  const headers: Record<string, string> = {
    Accept: "application/json",
    ...(options.headers ?? {}),
  };

  let requestBody: BodyInit | undefined;
  if (options.body instanceof FormData) {
    requestBody = options.body;
  } else if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    requestBody = JSON.stringify(options.body);
  }

  try {
    const response = await fetch(url, {
      method: options.method ?? "GET",
      headers,
      body: requestBody,
      signal: controller.signal,
    });

    const text = await response.text();
    let parsed: unknown = undefined;
    if (text.length > 0) {
      try {
        parsed = JSON.parse(text);
      } catch {
        if (!response.ok) {
          throw new ApiClientError({
            status: response.status,
            code: `HTTP_${response.status}`,
            message: text || `Request failed with status ${response.status}.`,
          });
        }
        throw new ApiClientError({
          status: response.status,
          code: "INVALID_JSON_RESPONSE",
          message: "Backend returned a non-JSON response payload.",
        });
      }
    }

    if (!response.ok) {
      const errorObj = (parsed as { error?: ApiErrorDetailPayload } | undefined)?.error;
      if (errorObj && typeof errorObj.message === "string") {
        throw new ApiClientError({
          status: response.status,
          code: errorObj.code || `HTTP_${response.status}`,
          message: errorObj.message,
          details: errorObj.details ?? {},
        });
      }
      throw new ApiClientError({
        status: response.status,
        code: `HTTP_${response.status}`,
        message: `Request failed with HTTP status ${response.status}.`,
      });
    }

    return parsed as T;
  } catch (err) {
    if (err instanceof ApiClientError) {
      throw err;
    }
    if (timedOut) {
      throw new ApiClientError({
        code: "REQUEST_TIMEOUT",
        message: `Request timed out after ${timeoutMs} ms (${normalizedPath}).`,
        isTimeout: true,
      });
    }
    if (err instanceof DOMException && err.name === "AbortError") {
      throw new ApiClientError({
        code: "REQUEST_ABORTED",
        message: "Request was cancelled.",
      });
    }
    throw new ApiClientError({
      code: "NETWORK_ERROR",
      message:
        err instanceof Error
          ? `Unable to reach NAVGUARD API: ${err.message}`
          : "Unable to reach NAVGUARD API.",
      isNetworkError: true,
    });
  } finally {
    clearTimeout(timeoutId);
    unlink();
  }
}
