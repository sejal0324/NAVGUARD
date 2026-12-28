import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
} from "react";

import { ApiClientError } from "../api/client";
import {
  DatasetDetailResponse,
  DatasetListResponse,
  getDatasetDetail,
  listDatasets,
  NavigationAnalysisResultPayload,
  QualityAnalysisResponse,
  runDatasetQuality,
} from "../api/datasets";
import {
  EvaluationDatasetRegistryResponse,
  listEvaluationDatasets,
} from "../api/evaluation";
import { fetchHealth, HealthResponse } from "../api/health";
import { JobType } from "../api/jobs";
import { AnomalyReplayFocusTarget } from "../utils/anomalyLinks";

export type ApiConnectionStatus = "checking" | "connected" | "disconnected";

export interface CompletedJobCacheEntry {
  jobId: string;
  jobType: JobType;
  datasetId: string | null;
  completedAtUtc: string | null;
  result: Record<string, unknown>;
}

interface NavguardContextValue {
  health: HealthResponse | null;
  healthStatus: ApiConnectionStatus;
  healthError: string | null;
  refreshHealth: () => Promise<void>;

  datasetList: DatasetListResponse | null;
  datasetsLoading: boolean;
  datasetsError: string | null;
  refreshDatasets: () => Promise<void>;

  selectedDatasetId: string | null;
  selectDataset: (datasetId: string | null) => void;

  selectedDatasetDetail: DatasetDetailResponse | null;
  detailLoading: boolean;
  detailError: string | null;
  refreshSelectedDetail: () => Promise<void>;

  selectedDatasetQuality: QualityAnalysisResponse | null;
  qualityLoading: boolean;
  qualityError: string | null;
  runSelectedDatasetQuality: () => Promise<void>;

  latestResultsByType: Partial<Record<JobType, CompletedJobCacheEntry>>;
  resultsByDatasetAndType: Record<string, Partial<Record<JobType, CompletedJobCacheEntry>>>;
  getCachedDatasetResult: (
    datasetId: string | null,
    jobType: JobType,
  ) => CompletedJobCacheEntry | null;
  recordCompletedJobResult: (entry: CompletedJobCacheEntry) => void;
  selectedNavigationPreview: NavigationAnalysisResultPayload | null;

  evaluationRegistry: EvaluationDatasetRegistryResponse | null;
  evaluationRegistryLoading: boolean;
  evaluationRegistryError: string | null;
  loadEvaluationRegistry: (forceRefresh?: boolean) => Promise<void>;

  focusedReplayAnomaly: AnomalyReplayFocusTarget | null;
  setFocusedReplayAnomaly: (target: AnomalyReplayFocusTarget | null) => void;
}

const NavguardContext = createContext<NavguardContextValue | null>(null);

function formatError(err: unknown): string {
  if (err instanceof ApiClientError) {
    return `${err.code}: ${err.message}`;
  }
  return err instanceof Error ? err.message : "Unknown error";
}

export function NavguardProvider({ children }: { children: React.ReactNode }) {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthStatus, setHealthStatus] = useState<ApiConnectionStatus>("checking");
  const [healthError, setHealthError] = useState<string | null>(null);

  const [datasetList, setDatasetList] = useState<DatasetListResponse | null>(null);
  const [datasetsLoading, setDatasetsLoading] = useState<boolean>(false);
  const [datasetsError, setDatasetsError] = useState<string | null>(null);

  const [selectedDatasetId, setSelectedDatasetId] = useState<string | null>(null);
  const [detailsById, setDetailsById] = useState<Record<string, DatasetDetailResponse>>({});
  const [detailLoading, setDetailLoading] = useState<boolean>(false);
  const [detailError, setDetailError] = useState<string | null>(null);

  const [qualityById, setQualityById] = useState<Record<string, QualityAnalysisResponse>>({});
  const [qualityLoading, setQualityLoading] = useState<boolean>(false);
  const [qualityError, setQualityError] = useState<string | null>(null);

  const [latestResultsByType, setLatestResultsByType] = useState<
    Partial<Record<JobType, CompletedJobCacheEntry>>
  >({});
  const [resultsByDatasetAndType, setResultsByDatasetAndType] = useState<
    Record<string, Partial<Record<JobType, CompletedJobCacheEntry>>>
  >({});

  const [evaluationRegistry, setEvaluationRegistry] =
    useState<EvaluationDatasetRegistryResponse | null>(null);
  const [evaluationRegistryLoading, setEvaluationRegistryLoading] =
    useState<boolean>(false);
  const [evaluationRegistryError, setEvaluationRegistryError] = useState<string | null>(
    null,
  );
  const [focusedReplayAnomaly, setFocusedReplayAnomaly] =
    useState<AnomalyReplayFocusTarget | null>(null);

  const mountedRef = useRef(true);
  const healthInFlightRef = useRef<Promise<void> | null>(null);
  const datasetsInFlightRef = useRef<Promise<void> | null>(null);
  const detailInFlightRef = useRef<Record<string, Promise<void> | undefined>>({});
  const evalRegistryInFlightRef = useRef<Promise<void> | null>(null);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const refreshHealth = useCallback(async () => {
    if (healthInFlightRef.current) {
      return healthInFlightRef.current;
    }
    const run = (async () => {
      setHealthStatus("checking");
      setHealthError(null);
      try {
        const data = await fetchHealth();
        if (!mountedRef.current) return;
        setHealth(data);
        setHealthStatus("connected");
      } catch (err) {
        if (!mountedRef.current) return;
        setHealth(null);
        setHealthStatus("disconnected");
        setHealthError(formatError(err));
      } finally {
        healthInFlightRef.current = null;
      }
    })();
    healthInFlightRef.current = run;
    return run;
  }, []);

  const refreshDatasets = useCallback(async () => {
    if (datasetsInFlightRef.current) {
      return datasetsInFlightRef.current;
    }
    const run = (async () => {
      setDatasetsLoading(true);
      setDatasetsError(null);
      try {
        const data = await listDatasets();
        if (!mountedRef.current) return;
        setDatasetList(data);
        setSelectedDatasetId((prev) => {
          if (prev === null) return null;
          const stillExists = data.datasets.some((item) => item.dataset_id === prev);
          return stillExists ? prev : null;
        });
      } catch (err) {
        if (!mountedRef.current) return;
        setDatasetsError(formatError(err));
      } finally {
        datasetsInFlightRef.current = null;
        if (mountedRef.current) {
          setDatasetsLoading(false);
        }
      }
    })();
    datasetsInFlightRef.current = run;
    return run;
  }, []);

  const fetchDetailForId = useCallback(async (datasetId: string) => {
    const existing = detailInFlightRef.current[datasetId];
    if (existing) {
      return existing;
    }
    const run = (async () => {
      setDetailLoading(true);
      setDetailError(null);
      try {
        const detail = await getDatasetDetail(datasetId);
        if (!mountedRef.current) return;
        setDetailsById((prev) => ({ ...prev, [datasetId]: detail }));
      } catch (err) {
        if (!mountedRef.current) return;
        setDetailError(formatError(err));
      } finally {
        delete detailInFlightRef.current[datasetId];
        if (mountedRef.current) {
          setDetailLoading(false);
        }
      }
    })();
    detailInFlightRef.current[datasetId] = run;
    return run;
  }, []);

  const selectDataset = useCallback(
    (datasetId: string | null) => {
      setSelectedDatasetId(datasetId);
      setDetailError(null);
      setQualityError(null);
      if (datasetId !== null && !detailsById[datasetId]) {
        void fetchDetailForId(datasetId);
      }
    },
    [detailsById, fetchDetailForId],
  );

  const refreshSelectedDetail = useCallback(async () => {
    if (!selectedDatasetId) return;
    await fetchDetailForId(selectedDatasetId);
  }, [fetchDetailForId, selectedDatasetId]);

  const runSelectedDatasetQuality = useCallback(async () => {
    if (!selectedDatasetId) return;
    setQualityLoading(true);
    setQualityError(null);
    try {
      const quality = await runDatasetQuality(selectedDatasetId);
      if (!mountedRef.current) return;
      setQualityById((prev) => ({ ...prev, [selectedDatasetId]: quality }));
    } catch (err) {
      if (!mountedRef.current) return;
      setQualityError(formatError(err));
    } finally {
      if (mountedRef.current) {
        setQualityLoading(false);
      }
    }
  }, [selectedDatasetId]);

  const recordCompletedJobResult = useCallback((entry: CompletedJobCacheEntry) => {
    setLatestResultsByType((prev) => ({
      ...prev,
      [entry.jobType]: entry,
    }));
    if (entry.datasetId) {
      const dsId = entry.datasetId;
      setResultsByDatasetAndType((prev) => ({
        ...prev,
        [dsId]: {
          ...(prev[dsId] ?? {}),
          [entry.jobType]: entry,
        },
      }));
    }
  }, []);

  const getCachedDatasetResult = useCallback(
    (datasetId: string | null, jobType: JobType): CompletedJobCacheEntry | null => {
      if (!datasetId) return null;
      return resultsByDatasetAndType[datasetId]?.[jobType] ?? null;
    },
    [resultsByDatasetAndType],
  );

  const loadEvaluationRegistry = useCallback(
    async (forceRefresh = false) => {
      if (!forceRefresh && evaluationRegistry) {
        return;
      }
      if (evalRegistryInFlightRef.current) {
        return evalRegistryInFlightRef.current;
      }
      const run = (async () => {
        setEvaluationRegistryLoading(true);
        setEvaluationRegistryError(null);
        try {
          const data = await listEvaluationDatasets(false);
          if (!mountedRef.current) return;
          setEvaluationRegistry(data);
        } catch (err) {
          if (!mountedRef.current) return;
          setEvaluationRegistryError(formatError(err));
        } finally {
          evalRegistryInFlightRef.current = null;
          if (mountedRef.current) {
            setEvaluationRegistryLoading(false);
          }
        }
      })();
      evalRegistryInFlightRef.current = run;
      return run;
    },
    [evaluationRegistry],
  );

  useEffect(() => {
    void refreshHealth();
    void refreshDatasets();
  }, [refreshHealth, refreshDatasets]);

  const selectedDatasetDetail =
    selectedDatasetId !== null ? detailsById[selectedDatasetId] ?? null : null;
  const selectedDatasetQuality =
    selectedDatasetId !== null ? qualityById[selectedDatasetId] ?? null : null;

  const navEntry = latestResultsByType.navigation;
  const selectedNavigationPreview =
    selectedDatasetId !== null &&
    navEntry &&
    navEntry.datasetId === selectedDatasetId
      ? (navEntry.result as unknown as NavigationAnalysisResultPayload)
      : null;

  return (
    <NavguardContext.Provider
      value={{
        health,
        healthStatus,
        healthError,
        refreshHealth,
        datasetList,
        datasetsLoading,
        datasetsError,
        refreshDatasets,
        selectedDatasetId,
        selectDataset,
        selectedDatasetDetail,
        detailLoading,
        detailError,
        refreshSelectedDetail,
        selectedDatasetQuality,
        qualityLoading,
        qualityError,
        runSelectedDatasetQuality,
        latestResultsByType,
        resultsByDatasetAndType,
        getCachedDatasetResult,
        recordCompletedJobResult,
        selectedNavigationPreview,
        evaluationRegistry,
        evaluationRegistryLoading,
        evaluationRegistryError,
        loadEvaluationRegistry,
        focusedReplayAnomaly,
        setFocusedReplayAnomaly,
      }}
    >
      {children}
    </NavguardContext.Provider>
  );
}

export function useNavguard(): NavguardContextValue {
  const ctx = useContext(NavguardContext);
  if (!ctx) {
    throw new Error("useNavguard must be used within a NavguardProvider");
  }
  return ctx;
}
