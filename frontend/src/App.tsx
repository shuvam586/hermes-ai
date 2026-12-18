import { useEffect, useState } from "react";
import { Building2, FileSpreadsheet, Moon, Plus, Receipt, ScrollText, Sun } from "lucide-react";
import { api } from "./api/client";
import type { Client } from "./api/types";
import { InvoiceQueue } from "./components/InvoiceQueue";
import { OnboardingPanel } from "./components/OnboardingPanel";
import { OpsMetricsBar } from "./components/OpsMetricsBar";
import { Button, ErrorNote, Modal, Spinner, useLoader, useTheme, useToast } from "./components/ui";

const CLIENT_KEY = "hermesrecon.clientId";
type Tab = "onboarding" | "invoices";

function NewClientModal({ onClose, onCreated }: { onClose: () => void; onCreated: (c: Client) => void }) {
  const notify = useToast();
  const [name, setName] = useState("");
  const [code, setCode] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function save() {
    setSaving(true);
    try {
      const c = await api.createClient(name, code);
      notify("success", `Client ${c.code} created`);
      onCreated(c);
    } catch (e) {
      setError(e);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      title="New client"
      subtitle="Each client has its own mapping specs, purchase orders and invoices."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={save} loading={saving} disabled={!name.trim() || !code.trim()}>
            Create client
          </Button>
        </>
      }
    >
      <div className="space-y-3 p-5">
        <div>
          <label className="label">Name</label>
          <input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="Acme Manufacturing Ltd" autoFocus />
        </div>
        <div>
          <label className="label">Code</label>
          <input
            className="input font-mono uppercase"
            value={code}
            onChange={(e) => setCode(e.target.value.replace(/[^A-Za-z0-9_-]/g, ""))}
            placeholder="ACME"
          />
          <p className="mt-1 text-xs text-zinc-500">Letters, digits, - and _. Must be unique.</p>
        </div>
        <ErrorNote error={error} />
      </div>
    </Modal>
  );
}

export default function App() {
  const { data: clients, error, loading, reload } = useLoader(() => api.listClients(), []);
  const [clientId, setClientId] = useState<string | null>(() => localStorage.getItem(CLIENT_KEY));
  const [tab, setTab] = useState<Tab>("onboarding");
  const [creating, setCreating] = useState(false);
  const [metricsKey, setMetricsKey] = useState(0);
  const bumpMetrics = () => setMetricsKey((k) => k + 1);
  const { theme, toggle: toggleTheme } = useTheme();

  // Fall back to the most recent client if the stored one no longer exists
  useEffect(() => {
    if (!clients?.length) return;
    if (!clientId || !clients.some((c) => c.id === clientId)) setClientId(clients[0].id);
  }, [clients, clientId]);

  useEffect(() => {
    if (clientId) localStorage.setItem(CLIENT_KEY, clientId);
  }, [clientId]);

  const client = clients?.find((c) => c.id === clientId);

  return (
    <div className="min-h-full">
      <header className="border-b border-zinc-200 bg-surface">
        <div className="mx-auto flex max-w-[1500px] items-center gap-4 px-6 py-3">
          <div className="flex items-center gap-2">
            <div className="rounded-md bg-zinc-900 p-1.5 text-surface">
              <ScrollText className="size-4" />
            </div>
            <div>
              <p className="text-sm leading-tight font-semibold text-zinc-900">HermesRecon</p>
              <p className="text-[11px] leading-tight text-zinc-500">Onboarding &amp; reconciliation console</p>
            </div>
          </div>

          <nav className="ml-6 flex gap-1" aria-label="Sections">
            {(
              [
                ["onboarding", "ERP onboarding", <FileSpreadsheet key="i" className="size-4" />],
                ["invoices", "Invoices", <Receipt key="i" className="size-4" />],
              ] as const
            ).map(([key, label, icon]) => (
              <button
                key={key}
                onClick={() => setTab(key)}
                aria-current={tab === key ? "page" : undefined}
                className={`flex items-center gap-1.5 rounded-md px-3 py-1.5 text-sm font-medium transition ${
                  tab === key ? "bg-zinc-100 text-zinc-900" : "text-zinc-500 hover:text-zinc-800"
                }`}
              >
                {icon}
                {label}
              </button>
            ))}
          </nav>

          <div className="ml-auto flex items-center gap-2">
            <select
              className="input w-auto max-w-sm min-w-56 py-1"
              value={clientId ?? ""}
              onChange={(e) => setClientId(e.target.value)}
              disabled={!clients?.length}
              aria-label="Client"
            >
              {!clients?.length && <option value="">No clients yet</option>}
              {clients?.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name} · {c.code}
                </option>
              ))}
            </select>
            <Button onClick={() => setCreating(true)} icon={<Plus className="size-4" />}>
              Client
            </Button>
            <Button
              variant="ghost"
              className="px-2"
              onClick={toggleTheme}
              aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
              title={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
              icon={theme === "dark" ? <Sun className="size-4" /> : <Moon className="size-4" />}
            />
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-[1500px] space-y-5 px-6 py-5">
        <OpsMetricsBar refreshKey={metricsKey} />

        {error ? (
          <ErrorNote error={error} />
        ) : loading && !clients ? (
          <Spinner label="Loading clients…" />
        ) : !client ? (
          <div className="card flex flex-col items-center gap-3 px-6 py-14 text-center">
            <Building2 className="size-10 text-zinc-300" />
            <p className="text-sm font-medium text-zinc-700">Create a client to start</p>
            <p className="max-w-sm text-sm text-zinc-500">Mapping specs, purchase orders and invoices are all kept per client.</p>
            <Button variant="primary" onClick={() => setCreating(true)} icon={<Plus className="size-4" />}>
              New client
            </Button>
          </div>
        ) : tab === "onboarding" ? (
          <OnboardingPanel key={client.id} clientId={client.id} onChanged={bumpMetrics} />
        ) : (
          <InvoiceQueue key={client.id} clientId={client.id} onChanged={bumpMetrics} />
        )}
      </main>

      {creating && (
        <NewClientModal
          onClose={() => setCreating(false)}
          onCreated={(c) => {
            setCreating(false);
            setClientId(c.id);
            void reload();
          }}
        />
      )}
    </div>
  );
}
