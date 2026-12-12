// Edición humana de la estrategia en revisión. El servidor la verifica; si la bloquea, no se guarda nada.
import { useState, type FormEvent } from "react";
import { campaigns, describeError, type Artifact, type CampaignDetail, type ClaimProblem, type StrategyPlan } from "./api";
import { useSession } from "./session";

const PROBLEM: Record<string, string> = {
  afirmacion_no_respaldada: "Afirmación comercial sin respaldo en la información aprobada",
  cifra_no_sustentada: "Cifra sin respaldo",
  canal_fuera_del_brief: "Canal fuera del brief",
  hecho_sin_fuente_autorizada: "Hecho sin fuente autorizada",
  mensaje_con_fuente_no_autorizada: "Mensaje con una fuente no autorizada",
  presupuesto_inventado: "Presupuesto que no figura en el brief",
  hecho_verificado_modificado: "Los hechos verificados no se pueden reescribir ni añadir",
  angulo_elegido_inexistente: "El ángulo elegido no existe",
};

const lines = (text: string) => text.split("\n").map((l) => l.trim()).filter(Boolean);

function Area({ label, value, onChange, rows = 2 }: { label: string; value: string; onChange: (v: string) => void; rows?: number }) {
  return (
    <label>
      {label}
      <textarea value={value} rows={rows} onChange={(e) => onChange(e.target.value)} />
    </label>
  );
}

type Column = { key: string; label: string; long?: boolean; fixed?: boolean };
type Item = Record<string, unknown>;

/** Lista editable de elementos con los mismos campos (segmentos, mensajes, canales, indicadores…). */
function Items({ title, columns, items, onChange, blank, max, min = 0, removable = Boolean(blank) }: {
  title: string; columns: Column[]; items: Item[]; onChange: (items: Item[]) => void; blank?: () => Item; max?: number; min?: number; removable?: boolean;
}) {
  const set = (index: number, key: string, value: unknown) => onChange(items.map((it, i) => (i === index ? { ...it, [key]: value } : it)));
  return (
    <fieldset className="group">
      <legend>{title}</legend>
      {items.map((item, index) => (
        <div key={index} className="subpanel form" role="group" aria-label={`${title} ${index + 1}`}>
          {columns.map((c) => {
            const raw = item[c.key];
            const text = Array.isArray(raw) ? raw.join("\n") : String(raw ?? "");
            const change = (v: string) => set(index, c.key, c.key === "needs" ? v.split("\n") : v);
            return c.fixed ? (
              <p key={c.key}><strong>{c.label}:</strong> {text}</p>
            ) : c.long ? (
              <Area key={c.key} label={c.label} value={text} onChange={change} />
            ) : (
              <label key={c.key}>{c.label}<input value={text} maxLength={160} onChange={(e) => change(e.target.value)} /></label>
            );
          })}
          {removable && items.length > min ? (
            <button type="button" className="btn btn-quiet small" onClick={() => onChange(items.filter((_, i) => i !== index))}>Quitar</button>
          ) : null}
        </div>
      ))}
      {blank && items.length < (max ?? 10) ? (
        <button type="button" className="btn small" onClick={() => onChange([...items, blank()])}>Añadir</button>
      ) : null}
    </fieldset>
  );
}

export function StrategyEditor({ campaign, a, onSaved, onCancel }: {
  campaign: CampaignDetail; a: Artifact; onSaved: (message: string) => void; onCancel: () => void;
}) {
  const { run } = useSession();
  const original = a.body as StrategyPlan;
  const [plan, setPlan] = useState<StrategyPlan>(original);
  const [text, setText] = useState({
    differentiators: original.positioning.differentiators.join("\n"),
    recommendations: original.recommendations.join("\n"),
    missing_information: original.missing_information.join("\n"),
    assumptions: original.assumptions.join("\n"),
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [blocked, setBlocked] = useState<{ problems: string[]; findings: ClaimProblem[] } | null>(null);
  const set = (patch: Partial<StrategyPlan>) => setPlan((p) => ({ ...p, ...patch }));
  const list = <K extends keyof StrategyPlan>(key: K) => (items: Item[]) => set({ [key]: items } as Partial<StrategyPlan>);

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setBlocked(null);
    const body: StrategyPlan = {
      ...plan,
      segments: plan.segments.map((s) => ({ ...s, needs: s.needs.map((n) => n.trim()).filter(Boolean) })),
      positioning: { ...plan.positioning, differentiators: lines(text.differentiators) },
      recommendations: lines(text.recommendations),
      missing_information: lines(text.missing_information),
      assumptions: lines(text.assumptions),
    };
    try {
      const result = await run((s) => campaigns.editStrategy(s, campaign.id, body, campaign.row_version, a.version_no));
      if (result.blocked) setBlocked(result.blocked);
      else onSaved("Nueva versión guardada. El verificador la aprobó automáticamente como PASA; sigue pendiente de aprobación humana.");
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="panel form strategy-editor" onSubmit={(e) => void save(e)} aria-labelledby="se-title">
      <h3 id="se-title">Editar estrategia (versión {a.version_no})</h3>
      <p className="muted">
        Se guarda como versión nueva, con tu usuario. No se llama a ningún proveedor de IA. Si el verificador comercial la bloquea, no se guarda.
        Quien edita no puede aprobarla.
      </p>
      <Area label="Resumen y objetivo" value={plan.summary} onChange={(v) => set({ summary: v })} rows={3} />
      <Area label="Posicionamiento" value={plan.positioning.statement} onChange={(v) => set({ positioning: { ...plan.positioning, statement: v } })} />
      <Area label="Diferenciadores (uno por línea)" value={text.differentiators} onChange={(v) => setText({ ...text, differentiators: v })} rows={3} />
      <Items title="Segmentos" items={plan.segments} onChange={list("segments")} max={5} min={1}
        blank={() => ({ name: "", description: "", needs: [] })}
        columns={[{ key: "name", label: "Segmento" }, { key: "description", label: "Descripción", long: true }, { key: "needs", label: "Necesidades (una por línea)", long: true }]} />
      <Items title="Mensajes comerciales" items={plan.value_messages} onChange={list("value_messages")} min={1}
        blank={() => ({ segment: "", message: "", kb_version_ids: [] })}
        columns={[{ key: "segment", label: "Segmento" }, { key: "message", label: "Mensaje y llamada a la acción", long: true }]} />
      <Items title="Canales" items={plan.channels} onChange={list("channels")}
        columns={[{ key: "channel", label: "Canal", fixed: true }, { key: "role", label: "Función" }, { key: "rationale", label: "Justificación", long: true }]} />
      <Items title="Indicadores" items={plan.kpis} onChange={list("kpis")} max={8} min={1}
        blank={() => ({ name: "", description: "", measurement: "" })}
        columns={[{ key: "name", label: "Indicador" }, { key: "description", label: "Descripción", long: true }, { key: "measurement", label: "Cómo se mide", long: true }]} />
      <Items title="Riesgos y condiciones" items={plan.risks} onChange={list("risks")} max={8}
        blank={() => ({ risk: "", mitigation: "" })}
        columns={[{ key: "risk", label: "Riesgo", long: true }, { key: "mitigation", label: "Mitigación", long: true }]} />
      <Items title="Hipótesis por validar" items={plan.hypotheses} onChange={list("hypotheses")} max={10}
        blank={() => ({ statement: "", how_to_validate: "" })}
        columns={[{ key: "statement", label: "Hipótesis", long: true }, { key: "how_to_validate", label: "Cómo validarla", long: true }]} />
      <Items title="Hechos verificados (con su fuente; se pueden quitar)" items={plan.verified_facts} onChange={list("verified_facts")}
        removable columns={[{ key: "statement", label: "Hecho", fixed: true }]} />
      <Area label="Recomendaciones, casos ilustrativos y llamada a la acción (una por línea)" value={text.recommendations} onChange={(v) => setText({ ...text, recommendations: v })} rows={6} />
      <Area label="Pendientes de definición (uno por línea)" value={text.missing_information} onChange={(v) => setText({ ...text, missing_information: v })} rows={6} />
      <Area label="Supuestos (uno por línea)" value={text.assumptions} onChange={(v) => setText({ ...text, assumptions: v })} />
      {blocked ? (
        <div className="notice notice-error" role="alert">
          <p>El verificador bloqueó la edición. No se guardó nada.</p>
          <ul>
            {blocked.problems.map((p) => <li key={p}>{PROBLEM[p] ?? p}</li>)}
            {blocked.findings.map((f, i) => (
              <li key={i} className="small"><code>{f.ruta}</code>: {f.categoria}{f.termino ? ` «${f.termino}»` : ""}{f.cifra ? ` ${f.cifra}` : ""}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {error ? <p className="notice notice-error" role="alert">{error}</p> : null}
      <div className="row">
        <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? "Verificando…" : "Verificar y guardar versión"}</button>
        <button type="button" className="btn" onClick={onCancel} disabled={busy}>Cancelar</button>
      </div>
    </form>
  );
}
