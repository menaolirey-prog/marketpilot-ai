import { useCallback, useEffect, useState, type FormEvent } from "react";
import { describeError, llm, type LlmBudget, type LlmModel, type LlmRun, type LlmSettings, type LlmUsage } from "./api";
import { Loading } from "./components";
import { ErrorState } from "./Screens";
import { useSession } from "./session";

const STATUS_LABEL: Record<string, string> = {
  ok: "Correcta",
  error: "Con error",
  timeout: "Tiempo agotado",
  budget_rejected: "Rechazada por presupuesto",
  iniciado: "En curso",
};

function UsageBar({ budget }: { budget: LlmBudget }) {
  const limit = budget.limit_tokens;
  const used = budget.used_tokens + budget.reserved_tokens;
  const pct = limit && limit > 0 ? Math.min(100, Math.round((used / limit) * 100)) : null;
  return (
    <article className="panel">
      <h3>Uso del mes ({budget.period})</h3>
      <p>
        {budget.used_tokens.toLocaleString("es")} tokens usados
        {limit !== null ? ` de ${limit.toLocaleString("es")}` : " (sin límite de tokens)"} · costo estimado {budget.used_amount} {budget.currency ?? ""}
        {budget.limit_amount ? ` de ${budget.limit_amount}` : ""}
      </p>
      {pct !== null ? (
        <div className="bar" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} aria-label="Consumo del presupuesto">
          <div className={`bar-fill ${pct >= 90 ? "bar-hot" : ""}`} style={{ width: `${pct}%` }} />
        </div>
      ) : null}
      <p className="muted">{budget.hard_stop ? "Al agotarse, las ejecuciones se rechazan antes de llamar al proveedor." : "Límite informativo: no bloquea."}</p>
    </article>
  );
}

function SettingsForm({ settings, models, onSaved }: { settings: LlmSettings | null; models: LlmModel[]; onSaved: () => void }) {
  const { run } = useSession();
  const [model, setModel] = useState(settings?.model ?? models[0]?.model ?? "");
  const [maxTokens, setMaxTokens] = useState(settings?.max_tokens ?? 1024);
  const [timeout, setTimeoutS] = useState(settings?.timeout_seconds ?? 30);
  const [retries, setRetries] = useState(settings?.max_retries ?? 2);
  const [secretRef, setSecretRef] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ tone: "ok" | "error"; text: string } | null>(null);

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setNotice(null);
    try {
      await run((s) =>
        llm.putSettings(s, {
          provider: "mock",
          model,
          endpoint: settings?.endpoint ?? null,
          max_tokens: maxTokens,
          timeout_seconds: timeout,
          max_retries: retries,
          ...(secretRef.trim() ? { secret_ref: secretRef.trim() } : {}),
        }),
      );
      setSecretRef("");
      setNotice({ tone: "ok", text: "Configuración guardada." });
      onSaved();
    } catch (e) {
      setNotice({ tone: "error", text: describeError(e) });
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="panel form" onSubmit={(e) => void save(e)}>
      <h3>Configuración de IA de la empresa</h3>
      {notice ? <p className={`notice notice-${notice.tone}`}>{notice.text}</p> : null}
      <p className="muted">Proveedor: simulado (pruebas). Los modelos disponibles son los que tienen tarifa cargada por el operador.</p>
      <label>
        Modelo
        <select value={model} onChange={(e) => setModel(e.target.value)} required>
          {models.map((m) => (
            <option key={m.model} value={m.model}>
              {m.model} ({m.unit_price_in}/{m.unit_price_out} {m.currency} por 1.000 tokens)
            </option>
          ))}
        </select>
      </label>
      <div className="row">
        <label>
          Máximo de tokens por llamada
          <input type="number" min={1} max={100000} value={maxTokens} onChange={(e) => setMaxTokens(Number(e.target.value))} />
        </label>
        <label>
          Tiempo máximo (s)
          <input type="number" min={1} max={300} value={timeout} onChange={(e) => setTimeoutS(Number(e.target.value))} />
        </label>
        <label>
          Reintentos
          <input type="number" min={0} max={5} value={retries} onChange={(e) => setRetries(Number(e.target.value))} />
        </label>
      </div>
      <label>
        Referencia del secreto {settings?.has_secret ? "(ya configurada; déjala vacía para conservarla)" : ""}
        <input value={secretRef} onChange={(e) => setSecretRef(e.target.value)} placeholder="env:MARKETPILOT_SECRET_…" autoComplete="off" />
      </label>
      <p className="muted">Nunca pegues una clave aquí: solo una referencia a tu gestor de secretos. Las claves no se guardan ni se muestran.</p>
      <button type="submit" className="btn btn-primary" disabled={busy || !model}>
        {busy ? "Guardando…" : "Guardar configuración"}
      </button>
    </form>
  );
}

function BudgetForm({ budget, onSaved }: { budget: LlmBudget | null; onSaved: () => void }) {
  const { run } = useSession();
  const [tokens, setTokens] = useState(budget?.limit_tokens?.toString() ?? "");
  const [amount, setAmount] = useState(budget?.limit_amount ?? "");
  const [currency, setCurrency] = useState(budget?.currency ?? "USD");
  const [hard, setHard] = useState(budget?.hard_stop ?? true);
  const [notice, setNotice] = useState<{ tone: "ok" | "error"; text: string } | null>(null);

  async function save(event: FormEvent) {
    event.preventDefault();
    setNotice(null);
    try {
      await run((s) =>
        llm.putBudget(s, {
          limit_tokens: tokens.trim() ? Number(tokens) : null,
          limit_amount: amount.trim() || null,
          currency: amount.trim() ? currency.toUpperCase() : null,
          hard_stop: hard,
        }),
      );
      setNotice({ tone: "ok", text: "Presupuesto guardado." });
      onSaved();
    } catch (e) {
      setNotice({ tone: "error", text: describeError(e) });
    }
  }

  return (
    <form className="panel form" onSubmit={(e) => void save(e)}>
      <h3>Presupuesto del mes</h3>
      {notice ? <p className={`notice notice-${notice.tone}`}>{notice.text}</p> : null}
      <div className="row">
        <label>
          Límite de tokens
          <input type="number" min={0} value={tokens} onChange={(e) => setTokens(e.target.value)} placeholder="sin límite" />
        </label>
        <label>
          Límite de costo
          <input value={amount} onChange={(e) => setAmount(e.target.value)} inputMode="decimal" placeholder="sin límite" />
        </label>
        <label>
          Moneda
          <input value={currency} onChange={(e) => setCurrency(e.target.value.toUpperCase().slice(0, 3))} maxLength={3} />
        </label>
      </div>
      <label className="check">
        <input type="checkbox" checked={hard} onChange={(e) => setHard(e.target.checked)} /> Bloquear al agotarse (recomendado)
      </label>
      <button type="submit" className="btn btn-primary">
        Guardar presupuesto
      </button>
    </form>
  );
}

export function LlmView() {
  const { run, tenant } = useSession();
  const canManage = ["admin", "owner"].includes(tenant?.role ?? "");
  const [budget, setBudget] = useState<LlmBudget | null | undefined>(undefined);
  const [runs, setRuns] = useState<LlmRun[]>([]);
  const [usage, setUsage] = useState<LlmUsage[]>([]);
  const [settings, setSettings] = useState<LlmSettings | null>(null);
  const [models, setModels] = useState<LlmModel[]>([]);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState<{ tone: "ok" | "error"; text: string } | null>(null);

  const load = useCallback(async () => {
    try {
      setBudget(await run((s) => llm.budget(s)));
      setRuns(await run((s) => llm.runs(s)));
      setUsage(await run((s) => llm.usage(s)));
      if (canManage) {
        setSettings(await run((s) => llm.settings(s)));
        setModels(await run((s) => llm.models(s)));
      }
      setError(null);
    } catch (e) {
      setError(e);
    }
  }, [run, canManage]);
  useEffect(() => {
    setBudget(undefined);
    void load();
  }, [load, tenant?.id]);

  if (error) return <ErrorState error={error} />;
  if (budget === undefined) return <Loading label="Cargando uso de IA…" />;

  async function probe() {
    setNotice(null);
    try {
      const r = await run((s) => llm.probe(s));
      setNotice({ tone: "ok", text: `Ejecución de prueba: ${STATUS_LABEL[r.status] ?? r.status}.` });
      await load();
    } catch (e) {
      setNotice({ tone: "error", text: describeError(e) });
    }
  }

  return (
    <section aria-labelledby="llm-title">
      <header className="page-head">
        <div>
          <h2 id="llm-title">Uso de IA</h2>
          <p className="muted">Ejecuciones, tokens y costos por empresa. No se guardan prompts ni respuestas.</p>
        </div>
        {canManage ? (
          <button type="button" className="btn" onClick={() => void probe()}>
            Ejecutar prueba simulada
          </button>
        ) : null}
      </header>
      {notice ? (
        <p className={`notice notice-${notice.tone}`} role={notice.tone === "error" ? "alert" : "status"}>
          {notice.text}
        </p>
      ) : null}
      {budget ? <UsageBar budget={budget} /> : <p className="notice notice-info">No hay presupuesto configurado para este mes: las ejecuciones se rechazan hasta que un administrador lo defina.</p>}
      {usage.length ? (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th scope="col">Agente</th>
                <th scope="col">Ejecuciones</th>
                <th scope="col">Correctas</th>
                <th scope="col">Tokens</th>
                <th scope="col">Costo estimado</th>
              </tr>
            </thead>
            <tbody>
              {usage.map((u) => (
                <tr key={u.agent}>
                  <td>{u.agent}</td>
                  <td>{u.runs}</td>
                  <td>{u.ok}</td>
                  <td>{u.tokens.toLocaleString("es")}</td>
                  <td>{u.cost_estimate}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      <h3>Últimas ejecuciones</h3>
      {runs.length === 0 ? (
        <p className="muted">Todavía no hay ejecuciones.</p>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th scope="col">Fecha</th>
                <th scope="col">Agente</th>
                <th scope="col">Modelo</th>
                <th scope="col">Estado</th>
                <th scope="col">Tokens</th>
                <th scope="col">Costo estimado</th>
                <th scope="col">Costo real</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.id}>
                  <td>{new Date(r.created_at).toLocaleString("es")}</td>
                  <td>{r.agent}</td>
                  <td>{r.model}</td>
                  <td>
                    <span className={`badge ${r.status === "ok" ? "state-vigente" : "state-vencida"}`}>{STATUS_LABEL[r.status] ?? r.status}</span>
                    {r.error_code ? <span className="muted"> {r.error_code}</span> : null}
                  </td>
                  <td>{(r.tokens_in + r.tokens_out).toLocaleString("es")}</td>
                  <td>{r.cost_estimate}</td>
                  <td>{r.cost_actual ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {canManage ? (
        <div className="grid">
          <SettingsForm key={settings?.model ?? "none"} settings={settings} models={models} onSaved={() => void load()} />
          <BudgetForm key={budget?.period ?? "none"} budget={budget} onSaved={() => void load()} />
        </div>
      ) : null}
    </section>
  );
}
