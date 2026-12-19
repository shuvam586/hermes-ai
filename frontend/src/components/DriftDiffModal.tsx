import { useEffect, useState } from "react";
import { ArrowRight, GitCompareArrows, Pencil, PlayCircle } from "lucide-react";
import { api, isSpecError } from "../api";
import type { CoercionWarning, DriftReport, MappingSpecPayload, PreviewRow } from "../api";
import { FIELD_META, cleanSpec, diffSpecs, transformLabel } from "../lib/spec";
import type { MappingDiff } from "../lib/spec";
import { PreviewTable } from "./PreviewTable";
import { Badge, Button, ErrorNote, Modal, useToast } from "./ui";

export interface DriftInput {
  batchId: string;
  filename: string;
  drift: DriftReport;
  existingSpec: MappingSpecPayload | null;
  existingVersion: number | null;
  draftSpec: MappingSpecPayload;
  previewRows?: PreviewRow[];
  warnings?: CoercionWarning[];
}

function MappingCell({ diff, side }: { diff: MappingDiff; side: "before" | "after" }) {
  const m = diff[side];
  const changed = diff.sourceChanged || diff.transformsChanged || diff.constantChanged;
  const mark = (on: boolean) =>
    changed && on ? (side === "before" ? "bg-red-100 text-red-800 line-through decoration-red-400" : "bg-emerald-100 text-emerald-800") : "";

  if (!m || (!m.source_col && !m.constant_value)) return <span className="text-zinc-300">not mapped</span>;
  return (
    <div className="flex flex-wrap items-center gap-1">
      {m.source_col ? (
        <code className={`rounded px-1 font-mono text-xs ${mark(diff.sourceChanged)}`}>{m.source_col}</code>
      ) : (
        <code className={`rounded px-1 font-mono text-xs ${mark(diff.constantChanged)}`}>"{m.constant_value}"</code>
      )}
      {m.transforms.map((t, i) => (
        <span key={i} className="flex items-center gap-1">
          <ArrowRight className="size-3 text-zinc-300" />
          <span className={`rounded border border-zinc-200 px-1.5 py-px text-[11px] ${mark(diff.transformsChanged)}`}>{transformLabel(t)}</span>
        </span>
      ))}
    </div>
  );
}

function DriftSummary({ drift }: { drift: DriftReport }) {
  if (drift.drift_type === "STRUCTURAL") {
    const renames = Object.entries(drift.rename_candidates ?? {});
    return (
      <div className="grid gap-3 text-sm sm:grid-cols-3">
        <div>
          <p className="label">Missing columns</p>
          <div className="flex flex-wrap gap-1">
            {drift.missing_columns.length ? drift.missing_columns.map((c) => <Badge key={c} tone="red">{c}</Badge>) : <span className="text-zinc-400">none</span>}
          </div>
        </div>
        <div>
          <p className="label">New columns</p>
          <div className="flex flex-wrap gap-1">
            {drift.new_columns.length ? drift.new_columns.map((c) => <Badge key={c} tone="green">{c}</Badge>) : <span className="text-zinc-400">none</span>}
          </div>
        </div>
        <div>
          <p className="label">Likely renames (by name similarity)</p>
          {renames.length ? (
            renames.map(([from, to]) => (
              <p key={from} className="font-mono text-xs">
                {from} → {to}
              </p>
            ))
          ) : (
            <span className="text-zinc-400">none confident; the LLM patch decides</span>
          )}
        </div>
      </div>
    );
  }
  return (
    <div className="space-y-2 text-sm">
      {Object.entries(drift.failing_fields).map(([field, f]) => (
        <div key={field} className="rounded-md bg-red-50 px-3 py-2 ring-1 ring-red-200 ring-inset">
          <p className="text-red-800">
            <b>{FIELD_META[field as keyof typeof FIELD_META]?.label ?? field}</b> from <code className="font-mono">{f.source_col}</code>:{" "}
            {(f.newly_null_pct * 100).toFixed(0)}% of values stopped converting (threshold {(f.threshold * 100).toFixed(0)}%)
          </p>
          <p className="mt-1 flex flex-wrap items-center gap-1 text-xs text-red-700">
            Failing values:
            {f.sample_raw_values.map((v, i) => (
              <code key={i} className="rounded bg-surface px-1 font-mono ring-1 ring-red-200">
                {v}
              </code>
            ))}
          </p>
        </div>
      ))}
    </div>
  );
}

export function DriftDiffModal({
  input,
  onClose,
  onApproved,
  onEditInStudio,
}: {
  input: DriftInput;
  onClose: () => void;
  onApproved: () => void;
  onEditInStudio: (spec: MappingSpecPayload) => void;
}) {
  const notify = useToast();
  const [rows, setRows] = useState<PreviewRow[]>(input.previewRows ?? []);
  const [invalidRows, setInvalidRows] = useState<PreviewRow[]>([]);
  const [warnings, setWarnings] = useState<CoercionWarning[]>(input.warnings ?? []);
  const [loadingPreview, setLoadingPreview] = useState(true);
  const [previewError, setPreviewError] = useState<unknown>(null);
  const [blocking, setBlocking] = useState<string[]>([]);
  const [previewAttempt, setPreviewAttempt] = useState(0);
  const [approving, setApproving] = useState(false);

  useEffect(() => {
    let live = true;
    setLoadingPreview(true);
    setPreviewError(null);
    api
      .previewSpec(input.batchId, input.draftSpec)
      .then((res) => {
        if (!live) return;
        setRows(res.preview_rows);
        setInvalidRows(res.invalid_rows ?? []);
        setWarnings(res.coercion_warnings);
        setBlocking(res.blocking_fields ?? []);
      })
      .catch((e) => live && setPreviewError(e))
      .finally(() => live && setLoadingPreview(false));
    return () => {
      live = false;
    };
  }, [input.batchId, input.draftSpec, previewAttempt]);

  const diffs = diffSpecs(input.existingSpec, input.draftSpec);
  const changedCount = diffs.filter((d) => d.sourceChanged || d.transformsChanged || d.constantChanged).length;
  const d = input.drift;
  const specBroken = isSpecError(previewError);

  async function approve() {
    setApproving(true);
    try {
      const res = await api.approveSpec(input.batchId, cleanSpec(input.draftSpec));
      notify("success", `Patch approved as spec v${res.version}`, `Replayed the quarantined batch: ${res.rows_loaded} of ${res.rows_total} rows loaded.`);
      onApproved();
    } catch (e) {
      notify("error", "Replay failed", e instanceof Error ? e.message : String(e));
    } finally {
      setApproving(false);
    }
  }

  return (
    <Modal
      open
      wide
      onClose={onClose}
      title={
        <span className="flex items-center gap-2">
          <GitCompareArrows className="size-5 text-red-500" />
          {d.drift_type === "STRUCTURAL" ? "Structural drift" : "Semantic drift"} quarantined
        </span>
      }
      subtitle={
        <>
          <code className="font-mono">{input.filename}</code>
          {d.drift_type === "STRUCTURAL" && d.jaccard_similarity !== null && (
            <> · header overlap {(d.jaccard_similarity * 100).toFixed(0)}% with spec v{d.matched_spec_version}</>
          )}
          {d.drift_type === "SEMANTIC" && <> · headers match spec v{d.matched_spec_version}, but values stopped converting</>}
        </>
      }
      footer={
        <>
          <span className="mr-auto text-sm text-zinc-500">
            {changedCount} field{changedCount === 1 ? "" : "s"} changed. Approving saves a new spec version and replays the stored file.
          </span>
          <Button onClick={() => onEditInStudio(input.draftSpec)} icon={<Pencil className="size-4" />}>
            Edit in Mapping Studio
          </Button>
          <Button
            variant="primary"
            onClick={approve}
            loading={approving}
            disabled={specBroken || blocking.length > 0}
            icon={<PlayCircle className="size-4" />}
          >
            Approve Patch &amp; Replay Batch
          </Button>
        </>
      }
    >
      <div className="space-y-5 p-5">
        <DriftSummary drift={d} />

        <div className="overflow-hidden rounded-md border border-zinc-200">
          <table className="min-w-full divide-y divide-zinc-200">
            <thead className="bg-zinc-50">
              <tr>
                <th className="th w-40">Field</th>
                <th className="th">Current · v{input.existingVersion ?? d.matched_spec_version}</th>
                <th className="th">Proposed patch</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-100">
              {diffs.map((diff) => {
                const changed = diff.sourceChanged || diff.transformsChanged || diff.constantChanged;
                return (
                  <tr key={diff.field} className={changed ? "bg-amber-50/40" : ""}>
                    <td className="td font-medium">
                      {FIELD_META[diff.field].label}
                      {changed && <span className="ml-1.5 inline-block size-1.5 rounded-full bg-amber-500 align-middle" title="Changed" />}
                    </td>
                    <td className="td">
                      <MappingCell diff={diff} side="before" />
                    </td>
                    <td className="td">
                      <MappingCell diff={diff} side="after" />
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        <div>
          <h3 className="mb-2 text-xs font-semibold tracking-wide text-zinc-500 uppercase">Patched spec on this batch · first 20 rows</h3>
          <ErrorNote
            error={previewError}
            title={
              specBroken
                ? "The patch can't run; edit it in Mapping Studio"
                : rows.length
                  ? "Couldn't re-run the preview; rows below are from the upload"
                  : "Couldn't run the preview"
            }
            onRetry={specBroken ? undefined : () => setPreviewAttempt((n) => n + 1)}
          />
          {!previewError && blocking.length > 0 && (
            <ErrorNote
              error={`${blocking.join(", ")}: over 5% of values still can't be converted.`}
              title="The patch doesn't fix the drift; edit it in Mapping Studio"
            />
          )}
          <PreviewTable rows={rows} invalidRows={invalidRows} warnings={warnings} loading={loadingPreview} />
        </div>
      </div>
    </Modal>
  );
}
