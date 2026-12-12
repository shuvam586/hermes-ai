import type { ReactNode } from "react";
import { Activity, BadgeCheck, GitPullRequestArrow, ScanSearch } from "lucide-react";
import { api } from "../api/client";
import { ms, pct } from "../lib/format";
import { useLoader } from "./ui";

function Kpi({
  icon,
  label,
  value,
  detail,
  hint,
}: {
  icon: ReactNode;
  label: string;
  value: string;
  detail: ReactNode;
  hint: string;
}) {
  return (
    <div className="card flex min-w-0 items-start gap-3 px-4 py-3" title={hint}>
      <div className="mt-0.5 rounded-md bg-zinc-100 p-1.5 text-zinc-500">{icon}</div>
      <div className="min-w-0">
        <p className="truncate text-xs font-medium text-zinc-500">{label}</p>
        <p className="tabular text-xl font-semibold tracking-tight text-zinc-900">{value}</p>
        <p className="truncate text-xs text-zinc-500">{detail}</p>
      </div>
    </div>
  );
}

/** Live KPIs from GET /metrics/summary, refreshed every 10 s and after actions via `refreshKey`. */
export function OpsMetricsBar({ refreshKey }: { refreshKey: number }) {
  const { data: m, error } = useLoader(() => api.metrics(), [refreshKey], 10_000);

  if (error && !m) {
    return (
      <div className="card px-4 py-3 text-sm text-red-700">
        Metrics unavailable: {error instanceof Error ? error.message : String(error)}. Is the API running on :8000?
      </div>
    );
  }

  return (
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      <Kpi
        icon={<BadgeCheck className="size-4" />}
        label="Invoice auto-approval rate"
        value={m ? pct(m.auto_approval_rate_pct) : "—"}
        detail={m ? `${m.auto_approved_invoices} of ${m.total_invoices} · ${m.needs_review_invoices} awaiting review` : " "}
        hint="Share of invoices with zero discrepancies, approved without a human."
      />
      <Kpi
        icon={<Activity className="size-4" />}
        label="Median compiled batch latency"
        value={m ? ms(m.p50_compiled_batch_ms) : "—"}
        detail={m ? `P95 ${ms(m.p95_compiled_batch_ms)} · full request ${ms(m.p50_batch_request_ms)}` : " "}
        hint="Profile + Polars compile time for batches run on an approved spec, with no LLM call. The full request adds storage upload and DB writes."
      />
      <Kpi
        icon={<GitPullRequestArrow className="size-4" />}
        label="Schema drift recoveries"
        value={m ? String(m.drift_recoveries) : "—"}
        detail={
          m ? (
            <>
              {m.drift_events} detected ·{" "}
              <span className={m.drift_quarantined_open ? "font-medium text-red-600" : ""}>
                {m.drift_quarantined_open} quarantined
              </span>
            </>
          ) : (
            " "
          )
        }
        hint="Drifted batches healed by an approved patch and replayed."
      />
      <Kpi
        icon={<ScanSearch className="size-4" />}
        label="Field-level extraction accuracy"
        value={m ? pct(m.field_extraction_accuracy_pct) : "—"}
        detail={
          m
            ? m.reviewed_invoices
              ? `${m.reviewed_invoices} reviewed · ${m.extraction_corrections} misreads · ${m.document_corrections} document errors`
              : "No operator-reviewed invoices yet"
            : " "
        }
        hint="1 − misread fields ÷ fields reviewed, over operator-resolved invoices. Fixes to errors printed on the document don't count."
      />
    </div>
  );
}
