import { Check, FileUp, Lock, RefreshCw, Trash2 } from "lucide-react";
import { FormEvent, useState } from "react";

import { ApiClientError } from "../api/client";
import {
  deleteDataset,
  DatasetSummary,
  uploadDataset,
} from "../api/datasets";
import { StatusBadge } from "../components/StatusBadge";
import { useNavguard } from "../context/NavguardContext";

function formatBytes(bytes: number | null): string {
  if (bytes === null || !Number.isFinite(bytes)) return "N/A";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MiB`;
}

export function DatasetsPage() {
  const {
    datasetList,
    datasetsLoading,
    datasetsError,
    refreshDatasets,
    selectedDatasetId,
    selectDataset,
    selectedDatasetDetail,
    selectedDatasetQuality,
    qualityLoading,
    runSelectedDatasetQuality,
  } = useNavguard();

  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [uploadSuccess, setUploadSuccess] = useState<string | null>(null);

  const [pendingDelete, setPendingDelete] = useState<DatasetSummary | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  const handleUploadSubmit = async (evt: FormEvent) => {
    evt.preventDefault();
    if (!selectedFile || uploading) return;

    setUploading(true);
    setUploadError(null);
    setUploadSuccess(null);

    try {
      const uploaded = await uploadDataset(selectedFile);
      setUploadSuccess(
        `Uploaded ${uploaded.filename} (${uploaded.schema_version}, ${uploaded.num_records} rows) as ${uploaded.dataset_id}.`,
      );
      setSelectedFile(null);
      await refreshDatasets();
      selectDataset(uploaded.dataset_id);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setUploadError(`${err.code}: ${err.message}`);
      } else {
        setUploadError(err instanceof Error ? err.message : "Upload failed.");
      }
    } finally {
      setUploading(false);
    }
  };

  const confirmDelete = async () => {
    if (!pendingDelete || deletingId) return;
    const targetId = pendingDelete.dataset_id;
    setDeletingId(targetId);
    setDeleteError(null);
    try {
      await deleteDataset(targetId);
      setPendingDelete(null);
      if (selectedDatasetId === targetId) {
        selectDataset(null);
      }
      await refreshDatasets();
    } catch (err) {
      setDeleteError(
        err instanceof ApiClientError
          ? `${err.code}: ${err.message}`
          : "Failed to delete dataset.",
      );
    } finally {
      setDeletingId(null);
    }
  };

  return (
    <div className="space-y-4">
      {/* CSV Upload Panel */}
      <section className="rounded border border-[#242d3a] bg-[#0f141b] p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-[#242d3a] pb-2.5">
          <div>
            <h2 className="text-sm font-semibold text-[#e6edf3]">
              Upload Telemetry CSV (Isolated Storage)
            </h2>
            <p className="text-xs text-[#8b949e]">
              Files are validated against supported schemas (legacy_v1, integrity_v2,
              integrity_v2.1) outside data/.
            </p>
          </div>
          <StatusBadge tone="info">POST /api/v1/datasets/upload</StatusBadge>
        </div>

        <form
          onSubmit={(e) => void handleUploadSubmit(e)}
          className="flex flex-wrap items-center gap-3"
        >
          <input
            type="file"
            accept=".csv,text/csv"
            aria-label="Select telemetry CSV file"
            onChange={(e) => {
              setSelectedFile(e.target.files?.[0] ?? null);
              setUploadError(null);
            }}
            className="block w-full max-w-md rounded border border-[#2c3544] bg-[#0d1117] px-2.5 py-1.5 font-mono text-xs text-[#c9d1d9] file:mr-3 file:rounded file:border-0 file:bg-[#1c2634] file:px-2.5 file:py-1 file:font-mono file:text-xs file:text-[#e6edf3]"
          />
          <button
            type="submit"
            disabled={!selectedFile || uploading}
            className="inline-flex items-center gap-1.5 rounded border border-[#2d4f73] bg-[#132234] px-3 py-1.5 text-xs font-medium text-[#74a9d8] hover:bg-[#192d45] disabled:cursor-not-allowed disabled:opacity-45"
          >
            <FileUp className="h-4 w-4" />
            {uploading ? "Uploading & Validating..." : "Upload CSV"}
          </button>
        </form>

        {uploadError && (
          <div
            role="alert"
            className="mt-3 rounded border border-[#6e2426] bg-[#2a1315] px-3 py-2 font-mono text-xs text-[#ff7b72]"
          >
            {uploadError}
          </div>
        )}
        {uploadSuccess && (
          <div className="mt-3 rounded border border-[#235634] bg-[#12261c] px-3 py-2 font-mono text-xs text-[#56d364]">
            {uploadSuccess}
          </div>
        )}
      </section>

      {/* Delete Confirmation Modal */}
      {pendingDelete && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="confirm-delete-title"
          className="rounded border border-[#6e2426] bg-[#1b1113] p-4"
        >
          <h3
            id="confirm-delete-title"
            className="font-mono text-xs font-semibold uppercase text-[#ff7b72]"
          >
            Confirm Upload Deletion
          </h3>
          <p className="mt-1 text-xs text-[#e6edf3]">
            Delete uploaded dataset{" "}
            <span className="font-mono text-[#ff7b72]">
              {pendingDelete.dataset_id}
            </span>{" "}
            ({pendingDelete.filename})? This permanently removes the uploaded copy
            from backend temporary storage.
          </p>
          {deleteError && (
            <p className="mt-2 font-mono text-xs text-[#ff7b72]">{deleteError}</p>
          )}
          <div className="mt-3 flex gap-2">
            <button
              type="button"
              disabled={deletingId !== null}
              onClick={() => void confirmDelete()}
              className="rounded border border-[#6e2426] bg-[#2a1315] px-3 py-1 font-mono text-xs text-[#ff7b72] hover:bg-[#3b1a1d] disabled:opacity-50"
            >
              {deletingId ? "Deleting..." : "Confirm Delete"}
            </button>
            <button
              type="button"
              onClick={() => {
                setPendingDelete(null);
                setDeleteError(null);
              }}
              className="rounded border border-[#2c3544] bg-[#161c25] px-3 py-1 font-mono text-xs text-[#c9d1d9]"
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {/* Registered Dataset Table */}
      <section className="rounded border border-[#242d3a] bg-[#0f141b] p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-[#242d3a] pb-2.5">
          <div>
            <h2 className="text-sm font-semibold text-[#e6edf3]">
              Registered Telemetry Datasets
            </h2>
            <p className="text-xs text-[#8b949e]">
              Workspace SITL datasets are strictly read-only; uploaded files may be
              selected or removed.
            </p>
          </div>
          <button
            type="button"
            onClick={() => void refreshDatasets()}
            className="inline-flex items-center gap-1.5 rounded border border-[#2c3544] bg-[#161c25] px-2.5 py-1 text-xs text-[#c9d1d9] hover:border-[#4c82af]"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </button>
        </div>

        {datasetsLoading && !datasetList ? (
          <div className="space-y-2" data-testid="datasets-table-loading">
            <div className="h-8 animate-pulse rounded bg-[#161c25]" />
            <div className="h-8 animate-pulse rounded bg-[#161c25]" />
          </div>
        ) : datasetsError ? (
          <div
            role="alert"
            className="rounded border border-[#6e2426] bg-[#2a1315] p-3 text-xs text-[#ff7b72]"
          >
            {datasetsError}
          </div>
        ) : !datasetList || datasetList.datasets.length === 0 ? (
          <div className="rounded border border-dashed border-[#2c3544] bg-[#0d1117] px-4 py-8 text-center font-mono text-xs text-[#8b949e]">
            No uploaded or workspace datasets available. Upload a valid NAVGUARD CSV above.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-[#242d3a] font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
                  <th className="py-2 pr-3">Dataset ID</th>
                  <th className="py-2 pr-3">Filename</th>
                  <th className="py-2 pr-3">Origin</th>
                  <th className="py-2 pr-3">Schema</th>
                  <th className="py-2 pr-3">Size</th>
                  <th className="py-2 pr-3">SHA-256</th>
                  <th className="py-2 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#1b222c]">
                {datasetList.datasets.map((ds) => {
                  const isSelected = ds.dataset_id === selectedDatasetId;
                  return (
                    <tr
                      key={ds.dataset_id}
                      className={isSelected ? "bg-[#141d29]" : "hover:bg-[#141922]"}
                    >
                      <td className="py-2 pr-3 font-mono text-[#e6edf3]">
                        {ds.dataset_id}
                      </td>
                      <td className="py-2 pr-3 font-mono text-[#c9d1d9]">
                        {ds.filename}
                      </td>
                      <td className="py-2 pr-3">
                        {ds.source_kind === "upload" ? (
                          <StatusBadge tone="info">UPLOAD</StatusBadge>
                        ) : (
                          <StatusBadge tone="neutral">
                            <Lock className="h-3 w-3" />
                            WORKSPACE RO
                          </StatusBadge>
                        )}
                      </td>
                      <td className="py-2 pr-3 font-mono text-[#74a9d8]">
                        {ds.schema_version ?? "—"}
                      </td>
                      <td className="py-2 pr-3 font-mono text-[#8b949e]">
                        {formatBytes(ds.byte_size)}
                      </td>
                      <td className="py-2 pr-3 font-mono text-[11px] text-[#8b949e]">
                        {ds.sha256 ? `${ds.sha256.slice(0, 12)}...` : "On load"}
                      </td>
                      <td className="py-2 text-right">
                        <div className="inline-flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => selectDataset(ds.dataset_id)}
                            className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 font-mono text-[11px] ${
                              isSelected
                                ? "border-[#235634] bg-[#12261c] text-[#56d364]"
                                : "border-[#2c3544] bg-[#161c25] text-[#c9d1d9] hover:border-[#4c82af]"
                            }`}
                          >
                            {isSelected && <Check className="h-3 w-3" />}
                            {isSelected ? "Selected" : "Select"}
                          </button>

                          {ds.deletable && (
                            <button
                              type="button"
                              aria-label={`Delete dataset ${ds.dataset_id}`}
                              onClick={() => {
                                setDeleteError(null);
                                setPendingDelete(ds);
                              }}
                              className="inline-flex items-center gap-1 rounded border border-[#6e2426] bg-[#2a1315] px-2 py-0.5 font-mono text-[11px] text-[#ff7b72] hover:bg-[#3a1a1d]"
                            >
                              <Trash2 className="h-3 w-3" />
                              Delete
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* Selected Dataset Quality & Metadata Drawer */}
      {selectedDatasetId && (
        <section className="rounded border border-[#242d3a] bg-[#0f141b] p-4">
          <div className="mb-3 flex items-center justify-between border-b border-[#242d3a] pb-2">
            <h3 className="text-sm font-semibold text-[#e6edf3]">
              Selected Dataset Audit: <span className="font-mono">{selectedDatasetId}</span>
            </h3>
            <button
              type="button"
              onClick={() => void runSelectedDatasetQuality()}
              disabled={qualityLoading}
              className="rounded border border-[#2d4f73] bg-[#132234] px-2.5 py-1 font-mono text-xs text-[#74a9d8] hover:bg-[#192d45] disabled:opacity-50"
            >
              {qualityLoading ? "Running Quality Audit..." : "Run Quality Audit"}
            </button>
          </div>
          {selectedDatasetDetail && (
            <div className="mb-3 grid grid-cols-2 gap-2 font-mono text-xs sm:grid-cols-4">
              <div className="rounded border border-[#242d3a] bg-[#0d1117] p-2">
                <span className="text-[10px] text-[#8b949e]">RECORDS</span>
                <div className="text-[#e6edf3]">{selectedDatasetDetail.num_records}</div>
              </div>
              <div className="rounded border border-[#242d3a] bg-[#0d1117] p-2">
                <span className="text-[10px] text-[#8b949e]">COLUMNS</span>
                <div className="text-[#e6edf3]">{selectedDatasetDetail.num_columns}</div>
              </div>
              <div className="rounded border border-[#242d3a] bg-[#0d1117] p-2">
                <span className="text-[10px] text-[#8b949e]">INVALID NUMERIC</span>
                <div className="text-[#e6edf3]">
                  {selectedDatasetDetail.invalid_numeric_count}
                </div>
              </div>
              <div className="rounded border border-[#242d3a] bg-[#0d1117] p-2">
                <span className="text-[10px] text-[#8b949e]">INVALID BOOL</span>
                <div className="text-[#e6edf3]">
                  {selectedDatasetDetail.invalid_boolean_count}
                </div>
              </div>
            </div>
          )}
          {selectedDatasetQuality ? (
            <div className="rounded border border-[#242d3a] bg-[#0d1117] p-3 font-mono text-xs text-[#c9d1d9]">
              <div>
                Observed streams:{" "}
                {selectedDatasetQuality.dataset_summary.supported_message_types_observed.join(
                  ", ",
                ) || "None"}
              </div>
              {selectedDatasetQuality.limitations.length > 0 && (
                <ul className="mt-2 list-disc space-y-1 pl-4 text-[11px] text-[#8b949e]">
                  {selectedDatasetQuality.limitations.map((lim) => (
                    <li key={lim}>{lim}</li>
                  ))}
                </ul>
              )}
            </div>
          ) : (
            <p className="font-mono text-xs text-[#8b949e]">
              Run Quality Audit to inspect message distribution, clock monotonicity, and
              sensor availability.
            </p>
          )}
        </section>
      )}
    </div>
  );
}
