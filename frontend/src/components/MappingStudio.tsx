import { useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import { ArrowRight, Hash, CalendarDays, Type, Shuffle, X, CheckCheck, RefreshCw } from "lucide-react";
import { api, isSpecError } from "../api";
import type {
  ColumnMapping,
  ColumnProfile,
  CoercionWarning,
  FileProfile,
  MappingSpecPayload,
  PreviewRow,
  TransformOpName,
} from "../api";
import {
  CANONICAL_FIELDS,
  DATE_FORMAT_SUGGESTIONS,
  FIELD_META,
  TRANSFORM_OPS,
  cleanSpec,
  newTransform,
  normalizeSpec,
} from "../lib/spec";
import { PreviewTable } from "./PreviewTable";
import { Badge, Button, ErrorNote, Modal, Spinner, useToast } from "./ui";

const DTYPE_ICON: Record<ColumnProfile["inferred_dtype"], ReactNode> = {
  numeric_like: <Hash className="size-3.5" />,
  date_like: <CalendarDays className="size-3.5" />,
  string: <Type className="size-3.5" />,
  mixed: <Shuffle className="size-3.5" />,
};

function confidenceTone(c: number) {
  if (c >= 0.9) return "bg-emerald-500";
  if (c >= 0.7) return "bg-amber-500";
  return "bg-red-500";
}

export interface StudioInput {
  batchId: string;
  filename: string;
  profile?: FileProfile;
  spec: MappingSpecPayload;
  previewRows?: PreviewRow[];
  warnings?: CoercionWarning[];
  title?: string;
}

// ---------------- Source columns (left) ----------------

function SourceColumns({
  profile,
  usage,
  focus,
  onFocus,
}: {
  profile: FileProfile;
  usage: Map<string, string[]>;
  focus: string | null;
  onFocus: (col: string | null) => void;
}) {
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex items-baseline justify-between px-4 pt-3 pb-2">
        <h3 className="text-xs font-semibold tracking-wide text-zinc-500 uppercase">Source columns</h3>
        <span className="text-xs text-zinc-400">
          {profile.columns.length} cols · {profile.row_count} rows
        </span>
      </div>
      <ul className="min-h-0 flex-1 space-y-1 overflow-auto px-2 pb-3">
        {profile.columns.map((c) => {
          const used = usage.get(c.column_name) ?? [];
          const active = focus === c.column_name;
          return (
            <li key={c.column_name}>
              <button
                onClick={() => onFocus(active ? null : c.column_name)}
                className={`w-full rounded-md border px-2.5 py-2 text-left transition ${
                  active
                    ? "border-indigo-400 bg-indigo-50"
                    : used.length
                      ? "border-zinc-200 bg-surface hover:border-zinc-300"
                      : "border-dashed border-zinc-200 bg-zinc-50/60 hover:border-zinc-300"
                }`}
                title={`Samples:\n${c.sample_values.join("\n")}`}
              >
                <div className="flex items-center gap-1.5">
                  <span className="text-zinc-400" title={c.inferred_dtype}>
                    {DTYPE_ICON[c.inferred_dtype]}
                  </span>
                  <code className={`truncate font-mono text-xs ${used.length ? "font-semibold text-zinc-900" : "text-zinc-500"}`}>
                    {c.column_name}
                  </code>
                  <span className="ml-auto text-[11px] text-zinc-400">{Math.round(c.null_pct * 100)}% null</span>
                </div>
                <div className="mt-1 truncate font-mono text-[11px] text-zinc-500">{c.sample_values.slice(0, 3).join(" · ") || "—"}</div>
                {used.length > 0 && (
                  <div className="mt-1 flex flex-wrap gap-1">
                    {used.map((f) => (
                      <Badge key={f} tone="indigo">
                        → {FIELD_META[f as keyof typeof FIELD_META]?.label ?? f}
                      </Badge>
                    ))}
                  </div>
                )}
              </button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

// ---------------- One canonical field (middle) ----------------

function FieldEditor({
  mapping,
  columns,
  highlighted,
  warning,
  onChange,
}: {
  mapping: ColumnMapping;
  columns: string[];
  highlighted: boolean;
  warning?: CoercionWarning;
  onChange: (m: ColumnMapping) => void;
}) {
  const meta = FIELD_META[mapping.target_field];
  const mode = mapping.source_col ? "column" : mapping.constant_value !== null ? "constant" : "none";
  const unmappedRequired = meta.required && !mapping.source_col && !mapping.constant_value;

  const setTransforms = (transforms: ColumnMapping["transforms"]) => onChange({ ...mapping, transforms });
  const move = (i: number, dir: -1 | 1) => {
    const t = [...mapping.transforms];
    const j = i + dir;
    if (j < 0 || j >= t.length) return;
    [t[i], t[j]] = [t[j], t[i]];
    setTransforms(t);
  };

  return (
    <div
      className={`grid grid-cols-[150px_220px_1fr] items-start gap-3 border-b border-zinc-100 px-4 py-2 transition ${
        highlighted ? "bg-indigo-50/60" : unmappedRequired ? "bg-red-50/50" : warning ? "bg-amber-50/50" : ""
      }`}
    >
      <div className="pt-1.5">
        <div className="flex items-center gap-1.5">
          <span
            className={`size-2 shrink-0 rounded-full ${confidenceTone(mapping.confidence)}`}
            title={`LLM confidence ${(mapping.confidence * 100).toFixed(0)}%`}
          />
          <span className="text-sm font-medium text-zinc-800">{meta.label}</span>
          {meta.required && <span className="text-red-500">*</span>}
        </div>
        <code className="ml-3.5 block font-mono text-[11px] leading-tight text-zinc-400">{mapping.target_field}</code>
      </div>

      <div className="space-y-1.5">
        <select
          className="input"
          value={mode === "column" ? `col:${mapping.source_col}` : mode}
          onChange={(e) => {
            const v = e.target.value;
            if (v === "none") onChange({ ...mapping, source_col: null, constant_value: null, transforms: [] });
            else if (v === "constant")
              onChange({ ...mapping, source_col: null, transforms: [], constant_value: mapping.constant_value ?? meta.defaultConstant ?? "" });
            else onChange({ ...mapping, source_col: v.slice(4), constant_value: null });
          }}
        >
          <option value="none">— not mapped —</option>
          <option value="constant">Constant value…</option>
          <optgroup label="Source column">
            {columns.map((c) => (
              <option key={c} value={`col:${c}`}>
                {c}
              </option>
            ))}
          </optgroup>
        </select>
        {mode === "constant" && (
          <input
            className="input font-mono"
            placeholder={meta.defaultConstant ?? "value"}
            value={mapping.constant_value ?? ""}
            onChange={(e) => onChange({ ...mapping, constant_value: e.target.value })}
          />
        )}
      </div>

      <div className="min-w-0 pt-0.5">
        {mode === "column" ? (
          <div className="flex flex-wrap items-center gap-1.5">
            {mapping.transforms.map((t, i) => (
              <div key={i} className="flex items-center gap-1">
                {i > 0 && <ArrowRight className="size-3 text-zinc-300" />}
                <div className="group flex items-center gap-1 rounded-md border border-zinc-200 bg-surface py-0.5 pr-0.5 pl-1 text-xs shadow-xs">
                  <button
                    className="w-2 text-zinc-400 opacity-0 group-hover:opacity-100 hover:text-zinc-700 disabled:invisible"
                    title="Move earlier"
                    onClick={() => move(i, -1)}
                    disabled={i === 0}
                  >
                    ‹
                  </button>
                  <span className="font-medium text-zinc-700">{TRANSFORM_OPS.find((o) => o.op === t.op)?.label}</span>
                  {t.op === "multiply" && (
                    <input
                      className="w-16 rounded border border-zinc-200 px-1 py-0.5 font-mono text-xs"
                      type="number"
                      step="any"
                      value={t.factor ?? ""}
                      onChange={(e) => {
                        const next = [...mapping.transforms];
                        next[i] = { ...t, factor: e.target.value === "" ? null : Number(e.target.value) };
                        setTransforms(next);
                      }}
                    />
                  )}
                  {t.op === "parse_date" && (
                    <>
                      <input
                        className="w-24 rounded border border-zinc-200 px-1 py-0.5 font-mono text-xs"
                        list="date-formats"
                        value={t.format ?? ""}
                        onChange={(e) => {
                          const next = [...mapping.transforms];
                          next[i] = { ...t, format: e.target.value };
                          setTransforms(next);
                        }}
                      />
                    </>
                  )}
                  <button
                    className="w-2 text-zinc-400 opacity-0 group-hover:opacity-100 hover:text-zinc-700 disabled:invisible"
                    title="Move later"
                    onClick={() => move(i, 1)}
                    disabled={i === mapping.transforms.length - 1}
                  >
                    ›
                  </button>
                  <button
                    className="rounded p-0.5 text-zinc-400 hover:bg-red-50 hover:text-red-600"
                    title="Remove"
                    onClick={() => setTransforms(mapping.transforms.filter((_, j) => j !== i))}
                  >
                    <X className="size-3" />
                  </button>
                </div>
              </div>
            ))}
            <select
              className="rounded-md border border-dashed border-zinc-300 bg-transparent px-1.5 py-1 text-xs text-zinc-500 hover:border-zinc-400"
              value=""
              onChange={(e) => e.target.value && setTransforms([...mapping.transforms, newTransform(e.target.value as TransformOpName)])}
              aria-label="Add transform"
            >
              <option value="">+ transform</option>
              {TRANSFORM_OPS.map((o) => (
                <option key={o.op} value={o.op} title={o.hint}>
                  {o.label}
                </option>
              ))}
            </select>
          </div>
        ) : (
          <p className="pt-1.5 text-xs text-zinc-400">
            {mode === "constant" ? "Every row gets this value." : meta.required ? "Required: map a column or set a constant." : "Optional; left empty."}
          </p>
        )}
        {warning && (
          <p className="mt-1.5 text-xs text-amber-700">
            {warning.failed_count} value{warning.failed_count === 1 ? "" : "s"} failed, e.g.{" "}
            <code className="font-mono">{warning.sample_failed_values[0]}</code>
          </p>
        )}
      </div>
    </div>
  );
}

// ---------------- Studio ----------------

export function MappingStudio({
  input,
  onClose,
  onApproved,
}: {
  input: StudioInput;
  onClose: () => void;
  onApproved: () => void;
}) {
  const notify = useToast();
  const [spec, setSpec] = useState(() => normalizeSpec(input.spec));
  const [profile, setProfile] = useState<FileProfile | undefined>(input.profile);
  const [rows, setRows] = useState<PreviewRow[]>(input.previewRows ?? []);
  const [invalidRows, setInvalidRows] = useState<PreviewRow[]>([]);
  const [warnings, setWarnings] = useState<CoercionWarning[]>(input.warnings ?? []);
  const [previewing, setPreviewing] = useState(false);
  const [previewError, setPreviewError] = useState<unknown>(null);
  const [blocking, setBlocking] = useState<string[]>([]);
  const [approving, setApproving] = useState(false);
  const [focus, setFocus] = useState<string | null>(null);
  const requestId = useRef(0);

  // Re-run the preview on the server whenever the spec changes (debounced).
  useEffect(() => {
    const id = ++requestId.current;
    setPreviewing(true);
    const timer = setTimeout(async () => {
      try {
        const res = await api.previewSpec(input.batchId, cleanSpec(spec));
        if (id !== requestId.current) return;
        setProfile(res.profile);
        setRows(res.preview_rows);
        setInvalidRows(res.invalid_rows ?? []);
        setWarnings(res.coercion_warnings);
        setBlocking(res.blocking_fields ?? []);
        setPreviewError(null);
      } catch (e) {
        if (id === requestId.current) setPreviewError(e);
      } finally {
        if (id === requestId.current) setPreviewing(false);
      }
    }, 500);
    return () => clearTimeout(timer);
  }, [spec, input.batchId]);

  const usage = useMemo(() => {
    const map = new Map<string, string[]>();
    for (const m of spec.column_mappings) {
      if (m.source_col) map.set(m.source_col, [...(map.get(m.source_col) ?? []), m.target_field]);
    }
    return map;
  }, [spec]);

  const missingRequired = spec.column_mappings.filter(
    (m) => FIELD_META[m.target_field].required && !m.source_col && !m.constant_value,
  );
  const warningByField = new Map(warnings.map((w) => [w.target_field, w]));
  // The server couldn't run this spec at all: approving would only be refused
  const specBroken = isSpecError(previewError);

  const update = (i: number, m: ColumnMapping) =>
    setSpec((s) => ({ ...s, column_mappings: s.column_mappings.map((x, j) => (j === i ? m : x)) }));

  async function approve() {
    setApproving(true);
    try {
      const res = await api.approveSpec(input.batchId, cleanSpec(spec));
      notify(
        "success",
        `Spec v${res.version} compiled`,
        `${res.rows_loaded} of ${res.rows_total} rows loaded into canonical POs in ${res.compile_ms} ms.`,
      );
      onApproved();
    } catch (e) {
      notify("error", "Approval failed", e instanceof Error ? e.message : String(e));
    } finally {
      setApproving(false);
    }
  }

  return (
    <Modal
      open
      wide
      onClose={onClose}
      title={input.title ?? "Mapping Studio"}
      subtitle={
        <>
          <code className="font-mono">{input.filename}</code> → <code className="font-mono">canonical_purchase_orders</code>
          {spec.notes && (
            <span className="mt-0.5 block truncate text-xs text-zinc-400" title={spec.notes}>
              LLM note: {spec.notes}
            </span>
          )}
        </>
      }
      footer={
        <>
          {missingRequired.length > 0 && (
            <span className="mr-auto text-sm text-red-600">
              Map every required field first: {missingRequired.map((m) => FIELD_META[m.target_field].label).join(", ")}
            </span>
          )}
          <Button onClick={() => setSpec(normalizeSpec(input.spec))} icon={<RefreshCw className="size-4" />}>
            Reset to draft
          </Button>
          <Button
            variant="primary"
            onClick={approve}
            loading={approving}
            disabled={missingRequired.length > 0 || specBroken || blocking.length > 0}
            icon={<CheckCheck className="size-4" />}
          >
            Approve &amp; Compile Spec
          </Button>
        </>
      }
    >
      <datalist id="date-formats">
        {DATE_FORMAT_SUGGESTIONS.map((f) => (
          <option key={f} value={f} />
        ))}
      </datalist>
      <div className="grid h-[calc(92vh-9rem)] grid-rows-[minmax(0,1.5fr)_minmax(0,1fr)]">
        <div className="grid min-h-0 grid-cols-[300px_1fr] border-b border-zinc-200">
          <div className="min-h-0 overflow-hidden border-r border-zinc-200 bg-zinc-50/70">
            {profile ? <SourceColumns profile={profile} usage={usage} focus={focus} onFocus={setFocus} /> : <Spinner label="Profiling file…" />}
          </div>
          <div className="min-h-0 overflow-auto">
            <div className="sticky top-0 z-10 grid grid-cols-[150px_220px_1fr] gap-3 border-b border-zinc-200 bg-surface/95 px-4 py-2 text-xs font-semibold tracking-wide text-zinc-500 uppercase backdrop-blur">
              <span>Target field</span>
              <span>Source</span>
              <span>Transforms (run left to right)</span>
            </div>
            {spec.column_mappings.map((m, i) => (
              <FieldEditor
                key={m.target_field}
                mapping={m}
                columns={profile?.columns.map((c) => c.column_name) ?? (m.source_col ? [m.source_col] : [])}
                highlighted={!!focus && m.source_col === focus}
                warning={warningByField.get(m.target_field)}
                onChange={(next) => update(i, next)}
              />
            ))}
          </div>
        </div>
        <div className="flex min-h-0 flex-col gap-2 p-4">
          <div className="flex items-center gap-2">
            <h3 className="text-xs font-semibold tracking-wide text-zinc-500 uppercase">Live preview · first 20 rows</h3>
            {previewing && <RefreshCw className="size-3.5 animate-spin text-zinc-400" />}
            <span className="ml-auto text-xs text-zinc-400">{CANONICAL_FIELDS.filter((f) => f.required).length} required fields marked *</span>
          </div>
          <ErrorNote
            error={previewError}
            title={specBroken ? "Fix this field to approve" : "Preview failed; it re-runs on your next edit"}
          />
          {!previewError && blocking.length > 0 && (
            <ErrorNote
              error={`${blocking.join(", ")}: over 5% of values can't be converted. Adjust the transforms; the next upload would be quarantined as drift.`}
              title="Fix before approving"
            />
          )}
          <PreviewTable rows={rows} invalidRows={invalidRows} warnings={warnings} loading={previewing} />
        </div>
      </div>
    </Modal>
  );
}
