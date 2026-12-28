import { lazy, Suspense } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";

import { Layout } from "./components/Layout";
import { NavguardProvider } from "./context/NavguardContext";
import { OverviewPage } from "./pages/OverviewPage";
import { PlaceholderPage } from "./pages/PlaceholderPage";

const DatasetsPage = lazy(() =>
  import("./pages/DatasetsPage").then((m) => ({ default: m.DatasetsPage })),
);
const LiveMonitoringPage = lazy(() =>
  import("./pages/LiveMonitoringPage").then((m) => ({
    default: m.LiveMonitoringPage,
  })),
);
const NavigationIntegrityPage = lazy(() =>
  import("./pages/NavigationIntegrityPage").then((m) => ({
    default: m.NavigationIntegrityPage,
  })),
);
const AnomalyDiagnosticsPage = lazy(() =>
  import("./pages/AnomalyDiagnosticsPage").then((m) => ({
    default: m.AnomalyDiagnosticsPage,
  })),
);
const FlightAnalysisPage = lazy(() =>
  import("./pages/FlightAnalysisPage").then((m) => ({
    default: m.FlightAnalysisPage,
  })),
);
const ExperimentsPage = lazy(() =>
  import("./pages/ExperimentsPage").then((m) => ({
    default: m.ExperimentsPage,
  })),
);
const EvaluationPage = lazy(() =>
  import("./pages/EvaluationPage").then((m) => ({
    default: m.EvaluationPage,
  })),
);
const ReportsPage = lazy(() =>
  import("./pages/ReportsPage").then((m) => ({
    default: m.ReportsPage,
  })),
);

function RouteLoadingFallback() {
  return (
    <div className="rounded border border-[#242d3a] bg-[#0f141b] p-6 text-center font-mono text-xs text-[#74a9d8]">
      Loading workstation module...
    </div>
  );
}

export function AppRoutes() {
  return (
    <Suspense fallback={<RouteLoadingFallback />}>
      <Routes>
        <Route element={<Layout />}>
          <Route path="/" element={<OverviewPage />} />
          <Route path="/live" element={<LiveMonitoringPage />} />
          <Route path="/datasets" element={<DatasetsPage />} />
          <Route
            path="/telemetry"
            element={
              <PlaceholderPage
                title="Telemetry Stream & Aligned Traces Directory"
                milestoneNote="HISTORICAL TELEMETRY / READ-ONLY"
                backendEndpoints={[
                  "POST /api/v1/datasets/{dataset_id}/quality",
                  "POST /api/v1/datasets/{dataset_id}/navigation (series_rows preview)",
                ]}
                description="Multi-rate aligned MAVLink telemetry inspector (GPS_RAW_INT, GLOBAL_POSITION_INT, HIGHRES_IMU, ATTITUDE, ESTIMATOR_STATUS). Live MAVLink streaming is not implemented."
                relatedJobType="navigation"
                mode="telemetry"
              />
            }
          />
          <Route path="/navigation" element={<NavigationIntegrityPage />} />
          <Route path="/anomalies" element={<AnomalyDiagnosticsPage />} />
          <Route path="/analysis" element={<FlightAnalysisPage />} />
          <Route path="/experiments" element={<ExperimentsPage />} />
          <Route path="/evaluation" element={<EvaluationPage />} />
          <Route path="/reports" element={<ReportsPage />} />
          <Route
            path="/settings"
            element={
              <PlaceholderPage
                title="Workstation Settings & Provenance"
                milestoneNote="LOCAL WORKSTATION SCOPE"
                backendEndpoints={["GET /api/v1/health"]}
                description="Environment endpoint configuration (VITE_API_BASE_URL) and backend capability inspection. Authentication and persistent database storage are disabled."
                mode="settings"
              />
            }
          />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    </Suspense>
  );
}

export default function App() {
  return (
    <BrowserRouter>
      <NavguardProvider>
        <AppRoutes />
      </NavguardProvider>
    </BrowserRouter>
  );
}
