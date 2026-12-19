import { useState } from "react";
import { ChevronRight, Database, RefreshCw } from "lucide-react";
import { api, waitUntilProcessed } from "../api";
import type { Batch, BatchDetail } from "../api";
import { ms, relativeTime } from "../lib/format";
import { DriftDiffModal } from "./DriftDiffModal";
import type { DriftInput } from "./DriftDiffModal";
import { FileDrop } from "./FileDrop";
import { MappingStudio } from "./MappingStudio";
import type { StudioInput } from "./MappingStudio";
import { PreviewTable } from "./PreviewTable";
import { EmptyState, ErrorNote, Modal, Spinner, StatusBadge, useLoader, useToast } from "./ui";

export function OnboardingPanel({ clientId, onChanged }: { clientId: string; onChanged: () => void }) {
  const notify = useToast();
  const { data: batches, error, loading, reload } = useLoader(() => api.listBatches(clientId), [clientId], 15_000);
  const [uploading, setUploading] = useState(false);
  const [studio, setStudio] = useState<StudioInput | null>(null);
  const [drift, setDrift] = useState<DriftInput | null>(null);
  const [opening, setOpening] = useState<string | null>(null);
  const [droppedOf, setDroppedOf] = useState<Batch | null>(null);

  const refresh = () => {
    void reload();
    onChanged();
  };

  /** Follows a queued upload until the worker is done with it, then opens what it needs. */
  async function track(batchId: string, filename: string) {
    try {
      const batch = await waitUntilProcessed(() => api.getBatch(batchId));
      refresh();
      finish(batch);
    } catch (e) {
      notify("error", `Lost track of ${filename}`, e instanceof Error ? e.message : String(e));
    }
  }

  function finish(batch: BatchDetail) {
    if (batch.status === "COMPLETED") {
      notify(
        "success",
        `Batch compiled with spec v${batch.existing_spec_version ?? "?"}`,
        `${batch.rows_loaded} of ${batch.rows_total} rows loaded · ${ms(batch.compile_ms)} compile, no LLM call.`,
      );
    } else if (batch.status === "FAILED") {
      notify("error", `Processing ${batch.original_filename} failed`, batch.error ?? undefined);
    } else if (batch.status === "PENDING_MAPPING" && batch.draft_spec) {
      setStudio({ batchId: batch.id, filename: batch.original_filename, spec: batch.draft_spec, title: "New format: review the drafted mapping" });
    } else if (batch.status === "DRIFT_QUARANTINED" && batch.drift_report && batch.draft_spec) {
      notify("warning", `${batch.drift_report.drift_type === "STRUCTURAL" ? "Structural" : "Semantic"} drift detected`, "Batch quarantined. Review the proposed patch.");
      setDrift({
        batchId: batch.id,
        filename: batch.original_filename,
        drift: batch.drift_report,
        existingSpec: batch.existing_spec,
        existingVersion: batch.existing_spec_version,
        draftSpec: batch.draft_spec,
      });
    }
  }

  async function upload(file: File) {
    setUploading(true);
    try {
      const { batch_id } = await api.uploadErp(clientId, file);
      notify("success", `Queued ${file.name}`, "A worker is processing it. It opens here when it's ready.");
      refresh();
      void track(batch_id, file.name);
    } catch (e) {
      notify("error", `Upload of ${file.name} failed`, e instanceof Error ? e.message : String(e));
    } finally {
      setUploading(false);
    }
  }

  async function open(batch: Batch) {
    if (batch.status === "PENDING_MAPPING" && batch.draft_spec) {
      setStudio({ batchId: batch.id, filename: batch.original_filename, spec: batch.draft_spec, title: "Review the drafted mapping" });
    } else if (batch.status === "DRIFT_QUARANTINED" && batch.drift_report && batch.draft_spec) {
      setOpening(batch.id);
      try {
        const detail = await api.getBatch(batch.id);
        setDrift({
          batchId: batch.id,
          filename: batch.original_filename,
          drift: batch.drift_report,
          existingSpec: detail.existing_spec,
          existingVersion: detail.existing_spec_version,
          draftSpec: batch.draft_spec,
        });
      } catch (e) {
        notify("error", "Could not open batch", e instanceof Error ? e.message : String(e));
      } finally {
        setOpening(null);
      }
    }
  }

  const actionable = (b: Batch) => b.status === "PENDING_MAPPING" || b.status === "DRIFT_QUARANTINED";

  return (
    <div className="space-y-4">
      <FileDrop
        accept=".csv,.xlsx,.xls,.json"
        onFile={upload}
        busy={uploading}
        busyLabel="Uploading, profiling and matching against known specs… (a new format asks the LLM for a draft, ~10 s)"
        title="Upload an ERP purchase-order export"
        hint="CSV, XLSX or JSON. Known formats run the compiled spec with no LLM call; new or drifted ones open for review."
      />

      <div className="card overflow-hidden">
        <div className="border-b border-zinc-200 px-4 py-3">
          <h2 className="text-sm font-semibold text-zinc-800">Ingestion batches</h2>
        </div>
        {error ? (
          <div className="p-4">
            <ErrorNote error={error} />
          </div>
        ) : null}
        {loading && !batches ? (
          <Spinner />
        ) : batches && batches.length === 0 ? (
          <EmptyState icon={<Database className="size-10" />} title="No batches for this client yet">
            Upload an export above. The first file of a new format gets an LLM-drafted mapping for you to review.
          </EmptyState>
        ) : (
          <div className="overflow-auto">
            <table className="min-w-full divide-y divide-zinc-200">
              <thead className="bg-zinc-50">
                <tr>
                  <th className="th">File</th>
                  <th className="th">Status</th>
                  <th className="th text-right">Rows</th>
                  <th className="th text-right">Compile</th>
                  <th className="th text-right">Request</th>
                  <th className="th text-right">When</th>
                  <th className="th w-8" />
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-100">
                {batches?.map((b) => (
                  <tr
                    key={b.id}
                    onClick={() => actionable(b) && void open(b)}
                    className={actionable(b) ? "cursor-pointer hover:bg-zinc-50" : ""}
                  >
                    <td className="td max-w-72 truncate font-mono text-xs" title={b.original_filename}>
                      {b.original_filename}
                    </td>
                    <td className="td">
                      <span className="flex items-center gap-2">
                        <StatusBadge status={b.status} />
                        {b.drift_report && (
                          <span className="text-xs text-zinc-500">
                            {b.drift_report.drift_type.toLowerCase()} drift{b.status === "COMPLETED" && ", recovered"}
                          </span>
                        )}
                        {b.error && b.status !== "COMPLETED" && (
                          <span
                            className={`max-w-80 truncate text-xs ${b.status === "FAILED" ? "text-red-700" : "text-amber-700"}`}
                            title={b.error}
                          >
                            {b.error}
                          </span>
                        )}
                      </span>
                    </td>
                    <td className="td text-right">
                      {b.status === "COMPLETED" ? `${b.rows_loaded}/${b.rows_total}` : (b.rows_total ?? "—")}
                      {b.status === "COMPLETED" && (b.rows_total ?? 0) > (b.rows_loaded ?? 0) && (
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            setDroppedOf(b);
                          }}
                          className="ml-2 rounded text-xs font-medium text-amber-700 underline underline-offset-2 hover:text-amber-800"
                        >
                          {(b.rows_total ?? 0) - (b.rows_loaded ?? 0)} dropped
                        </button>
                      )}
                    </td>
                    <td className="td text-right">{ms(b.compile_ms)}</td>
                    <td className="td text-right text-zinc-500">{ms(b.execution_ms)}</td>
                    <td className="td text-right text-zinc-500">{relativeTime(b.created_at)}</td>
                    <td className="td text-zinc-400">
                      {opening === b.id ? <RefreshCw className="size-4 animate-spin" /> : actionable(b) ? <ChevronRight className="size-4" /> : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {studio && (
        <MappingStudio
          input={studio}
          onClose={() => setStudio(null)}
          onApproved={() => {
            setStudio(null);
            refresh();
          }}
        />
      )}
      {droppedOf && (
        <Modal
          open
          wide
          onClose={() => setDroppedOf(null)}
          title={`Rows dropped from ${droppedOf.original_filename}`}
          subtitle={`${(droppedOf.rows_total ?? 0) - (droppedOf.rows_loaded ?? 0)} of ${droppedOf.rows_total} rows weren't loaded: a required value was blank or couldn't be converted.${
            (droppedOf.dropped_rows?.length ?? 0) < (droppedOf.rows_total ?? 0) - (droppedOf.rows_loaded ?? 0)
              ? ` Showing the first ${droppedOf.dropped_rows?.length ?? 0}.`
              : ""
          }`}
        >
          {droppedOf.dropped_rows?.length ? (
            <PreviewTable rows={[]} invalidRows={droppedOf.dropped_rows} warnings={[]} />
          ) : (
            <p className="text-sm text-zinc-500">This batch was loaded before dropped rows were kept.</p>
          )}
        </Modal>
      )}
      {drift && (
        <DriftDiffModal
          input={drift}
          onClose={() => setDrift(null)}
          onApproved={() => {
            setDrift(null);
            refresh();
          }}
          onEditInStudio={(spec) => {
            setStudio({ batchId: drift.batchId, filename: drift.filename, spec, title: "Edit the drift patch" });
            setDrift(null);
          }}
        />
      )}
    </div>
  );
}
