import { useState } from "react";
import { ChevronRight, Database, RefreshCw } from "lucide-react";
import { api } from "../api/client";
import type { Batch, UploadResult } from "../api/types";
import { ms, relativeTime } from "../lib/format";
import { DriftDiffModal } from "./DriftDiffModal";
import type { DriftInput } from "./DriftDiffModal";
import { FileDrop } from "./FileDrop";
import { MappingStudio } from "./MappingStudio";
import type { StudioInput } from "./MappingStudio";
import { Badge, Button, EmptyState, ErrorNote, Spinner, StatusBadge, useLoader, useToast } from "./ui";

export function OnboardingPanel({ clientId, onChanged }: { clientId: string; onChanged: () => void }) {
  const notify = useToast();
  const { data: batches, error, loading, reload } = useLoader(() => api.listBatches(clientId), [clientId], 15_000);
  const [uploading, setUploading] = useState(false);
  const [studio, setStudio] = useState<StudioInput | null>(null);
  const [drift, setDrift] = useState<DriftInput | null>(null);
  const [opening, setOpening] = useState<string | null>(null);

  const refresh = () => {
    void reload();
    onChanged();
  };

  function handleUpload(result: UploadResult, filename: string) {
    if (result.status === "COMPLETED") {
      notify(
        "success",
        `Batch compiled with spec v${result.spec_version}`,
        `${result.rows_loaded} of ${result.rows_total} rows loaded · ${ms(result.compile_ms)} compile, no LLM call.`,
      );
    } else if (result.status === "PENDING_MAPPING") {
      setStudio({
        batchId: result.batch_id,
        filename,
        profile: result.profile,
        spec: result.draft_spec,
        previewRows: result.preview_rows,
        warnings: result.coercion_warnings,
        title: "New format: review the drafted mapping",
      });
    } else {
      notify("warning", `${result.drift_report.drift_type === "STRUCTURAL" ? "Structural" : "Semantic"} drift detected`, "Batch quarantined. Review the proposed patch.");
      setDrift({
        batchId: result.batch_id,
        filename,
        drift: result.drift_report,
        existingSpec: result.existing_spec,
        existingVersion: result.drift_report.matched_spec_version,
        draftSpec: result.draft_spec,
        previewRows: result.preview_rows,
        warnings: result.coercion_warnings,
      });
    }
    refresh();
  }

  async function upload(file: File) {
    setUploading(true);
    try {
      handleUpload(await api.uploadErp(clientId, file), file.name);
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
        hint="CSV, XLSX or JSON. Known header sets run the compiled spec with no LLM call; new or drifted ones open for review."
      />

      <div className="card overflow-hidden">
        <div className="flex items-center justify-between border-b border-zinc-200 px-4 py-2.5">
          <h2 className="text-sm font-semibold text-zinc-800">Ingestion batches</h2>
          <Button variant="ghost" onClick={() => void reload()} icon={<RefreshCw className="size-3.5" />}>
            Refresh
          </Button>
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
                  <th className="th">Detail</th>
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
                      <StatusBadge status={b.status} />
                    </td>
                    <td className="td text-xs text-zinc-500">
                      {b.drift_report ? (
                        <span className="flex items-center gap-1">
                          <Badge tone={b.status === "DRIFT_QUARANTINED" ? "red" : "neutral"}>{b.drift_report.drift_type.toLowerCase()} drift</Badge>
                          {b.status === "COMPLETED" && <span>recovered</span>}
                        </span>
                      ) : b.status === "PENDING_MAPPING" ? (
                        "awaiting mapping review"
                      ) : (
                        ""
                      )}
                    </td>
                    <td className="td text-right">
                      {b.status === "COMPLETED" ? `${b.rows_loaded}/${b.rows_total}` : (b.rows_total ?? "—")}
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
