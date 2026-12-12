import { useCallback, useEffect, useState, type FormEvent } from "react";
import { ApiError, campaigns, describeError, type Campaign, type CampaignDetail, type CampaignInput } from "./api";
import { ArtifactsPanel } from "./Artifacts";
import { NewCampaignAssistant } from "./NewCampaignAssistant";
import { Loading, StateMessage } from "./components";
import { ErrorState } from "./Screens";
import { Icon } from "./icons";
import { useSession } from "./session";

const STATE_LABEL: Record<string, string> = {
  BORRADOR: "Borrador",
  GENERANDO_ESTRATEGIA: "Generando estrategia",
  ESTRATEGIA_EN_REVISION: "Estrategia en revisión",
  ESTRATEGIA_APROBADA: "Estrategia aprobada",
  GENERANDO_CONTENIDO: "Generando contenido",
  VALIDANDO_AFIRMACIONES: "Validando afirmaciones",
  CONTENIDO_BLOQUEADO: "Contenido bloqueado",
  CONTENIDO_EN_REVISION: "Contenido en revisión",
  CONTENIDO_APROBADO: "Contenido aprobado",
  FALLIDA: "Fallida",
  CANCELADA: "Cancelada",
};

// Camino principal (los estados laterales FALLIDA/CANCELADA se muestran aparte).
const PATH = [
  "BORRADOR",
  "GENERANDO_ESTRATEGIA",
  "ESTRATEGIA_EN_REVISION",
  "ESTRATEGIA_APROBADA",
  "GENERANDO_CONTENIDO",
  "VALIDANDO_AFIRMACIONES",
  "CONTENIDO_EN_REVISION",
  "CONTENIDO_APROBADO",
];

const COMMAND_LABEL: Record<string, string> = {
  SUBMIT_BRIEF: "Enviar brief",
  REQUEST_STRATEGY_CHANGES: "Pedir cambios a la estrategia",
  APPROVE_STRATEGY: "Aprobar estrategia",
  START_CONTENT: "Iniciar contenido",
  REVALIDATE: "Revalidar",
  REGENERATE_CONTENT: "Regenerar contenido",
  REQUEST_CONTENT_CHANGES: "Pedir cambios al contenido",
  APPROVE_CONTENT: "Aprobar contenido",
  REOPEN_STRATEGY: "Reabrir estrategia",
  RETRY: "Reintentar",
  CANCEL: "Cancelar campaña",
};
const NEEDS_FEEDBACK = new Set(["REQUEST_STRATEGY_CHANGES", "REQUEST_CONTENT_CHANGES"]);
const PRIMARY = new Set(["SUBMIT_BRIEF", "APPROVE_STRATEGY", "START_CONTENT", "APPROVE_CONTENT"]);
const CHANNELS = ["email", "instagram", "facebook", "linkedin", "whatsapp", "sitio_web", "anuncios"];
const CHANNEL_LABEL: Record<string, string> = {
  email: "Correo",
  instagram: "Instagram",
  facebook: "Facebook",
  linkedin: "LinkedIn",
  whatsapp: "WhatsApp",
  sitio_web: "Sitio web",
  anuncios: "Anuncios",
};
const REASON_LABEL: Record<string, string> = {
  revoked: "revocada",
  expired: "vencida",
  superseded: "sustituida por una versión nueva",
  unavailable: "ya no disponible",
  not_yet_valid: "aún no vigente",
};

function stateTone(state: string): string {
  if (state === "CONTENIDO_APROBADO" || state === "ESTRATEGIA_APROBADA") return "vigente";
  if (state === "FALLIDA" || state === "CONTENIDO_BLOQUEADO") return "vencida";
  if (state === "CANCELADA") return "sustituida";
  if (state.startsWith("GENERANDO") || state.startsWith("VALIDANDO") || state.endsWith("EN_REVISION")) return "en_revision";
  return "borrador";
}

function StateBadge({ state }: { state: string }) {
  return <span className={`badge state-${stateTone(state)}`}>{STATE_LABEL[state] ?? state}</span>;
}

function money(c: { budget_amount: string | null; budget_currency: string | null }): string {
  return c.budget_amount ? `${c.budget_amount} ${c.budget_currency ?? ""}` : "—";
}

// ------------------------------------------------------------------ formulario
function BriefForm({
  initial,
  busy,
  submitLabel,
  onSubmit,
  onCancel,
}: {
  initial: CampaignInput;
  busy: boolean;
  submitLabel: string;
  onSubmit: (body: CampaignInput) => void;
  onCancel?: () => void;
}) {
  const [f, setF] = useState(initial);
  const toggle = (channel: string) =>
    setF((prev) => ({ ...prev, channels: prev.channels.includes(channel) ? prev.channels.filter((c) => c !== channel) : [...prev.channels, channel] }));

  function submit(event: FormEvent) {
    event.preventDefault();
    const hasBudget = Boolean(f.budget_amount);
    onSubmit({ ...f, budget_amount: hasBudget ? f.budget_amount : null, budget_currency: hasBudget ? (f.budget_currency || "USD").toUpperCase() : null });
  }

  return (
    <form className="panel form" onSubmit={submit}>
      <label>
        Nombre
        <input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} required maxLength={200} />
      </label>
      <label>
        Objetivo
        <textarea value={f.objective} onChange={(e) => setF({ ...f, objective: e.target.value })} rows={2} maxLength={2000} />
      </label>
      <label>
        Audiencia
        <textarea value={f.audience} onChange={(e) => setF({ ...f, audience: e.target.value })} rows={2} maxLength={2000} />
      </label>
      <fieldset className="channels">
        <legend>Canales</legend>
        {CHANNELS.map((c) => (
          <label key={c} className="check">
            <input type="checkbox" checked={f.channels.includes(c)} onChange={() => toggle(c)} />
            {CHANNEL_LABEL[c]}
          </label>
        ))}
      </fieldset>
      <div className="row">
        <label>
          Presupuesto
          <input value={f.budget_amount ?? ""} onChange={(e) => setF({ ...f, budget_amount: e.target.value.trim() || null })} inputMode="decimal" placeholder="0.00" />
        </label>
        <label>
          Moneda
          <input value={f.budget_currency ?? ""} onChange={(e) => setF({ ...f, budget_currency: e.target.value.toUpperCase().slice(0, 3) || null })} maxLength={3} placeholder="USD" />
        </label>
      </div>
      <div className="row">
        <button type="submit" className="btn btn-primary" disabled={busy || f.channels.length === 0 || !f.name.trim()}>
          {busy ? "Guardando…" : submitLabel}
        </button>
        {onCancel ? (
          <button type="button" className="btn" onClick={onCancel}>
            Cancelar
          </button>
        ) : null}
      </div>
    </form>
  );
}

const emptyBrief = (): CampaignInput => ({ name: "", objective: "", audience: "", channels: [], budget_amount: null, budget_currency: null });

// ------------------------------------------------------------------ detalle
// Motivos de rechazo de una generación (solo códigos, rutas de campo y categorías: nunca el texto generado).
const FAILURE_LABEL: Record<string, string> = {
  cifra_no_sustentada: "Cifra sin respaldo en la información autorizada",
  afirmacion_no_respaldada: "Afirmación comercial sin respaldo (testimonios, garantías, acceso, beneficios, resultados…)",
  canal_fuera_del_brief: "Canal fuera del brief",
  hecho_sin_fuente_autorizada: "Hecho sin fuente autorizada",
  mensaje_con_fuente_no_autorizada: "Mensaje con fuente no autorizada",
  presupuesto_no_suma: "El reparto no suma el presupuesto del brief",
  presupuesto_inventado: "Presupuesto inventado",
  json_validate_failed: "El proveedor rechazó su salida por no cumplir el esquema",
};

type Diagnostic = { ruta?: string; categoria?: string; codigo?: string; tipo?: string; cifra?: string; termino?: string };

function FailureDetail({ events }: { events: CampaignDetail["events"] }) {
  const last = [...events].reverse().find((e) => e.command === "GENERATION_FAILED");
  if (!last) return null;
  const p = last.payload as { reasons?: string[]; provider_code?: string; figure_findings?: Diagnostic[]; claim_findings?: Diagnostic[]; schema_errors?: Diagnostic[] };
  const items: Diagnostic[] = [...(p.figure_findings ?? []), ...(p.claim_findings ?? []), ...(p.schema_errors ?? [])];
  const reasons = [...(p.reasons ?? []), ...(p.provider_code ? [p.provider_code] : [])];
  if (!reasons.length && !items.length) return null;
  return (
    <div className="notice notice-info">
      <p>Motivo del rechazo (revisión humana obligatoria):</p>
      <ul>
        {reasons.map((r) => (
          <li key={r}>{FAILURE_LABEL[r] ?? r}</li>
        ))}
        {items.map((d, i) => (
          <li key={i} className="small">
            <code>{d.ruta ?? "—"}</code>: {d.categoria ?? d.tipo ?? "—"}
            {d.cifra ? ` · cifra ${d.cifra}` : ""}
            {d.termino ? ` · «${d.termino}»` : ""}
          </li>
        ))}
      </ul>
    </div>
  );
}

function CampaignView({ id, onChanged }: { id: string; onChanged: () => void }) {
  const { run } = useSession();
  const [c, setC] = useState<CampaignDetail | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState(false);
  const [feedbackFor, setFeedbackFor] = useState<string | null>(null);
  const [feedback, setFeedback] = useState("");

  const load = useCallback(async () => {
    try {
      setC(await run((s) => campaigns.get(s, id)));
      setError(null);
    } catch (e) {
      setError(e);
    }
  }, [run, id]);
  useEffect(() => {
    setC(null);
    void load();
  }, [load]);

  async function act(task: () => Promise<CampaignDetail | { campaign: CampaignDetail; replay: boolean }>, success: string) {
    setBusy(true);
    setNotice(null);
    try {
      const result = await task();
      setC("campaign" in result ? result.campaign : result);
      setNotice({ tone: "ok", text: success });
      setEditing(false);
      setFeedbackFor(null);
      setFeedback("");
      onChanged();
    } catch (e) {
      setNotice({ tone: "error", text: describeError(e) });
      if (e instanceof ApiError && ["stale_version", "invalid_transition"].includes(e.code)) await load();
    } finally {
      setBusy(false);
    }
  }

  if (error) return <ErrorState error={error} />;
  if (!c) return <Loading label="Cargando campaña…" />;
  const done = c.state === "CONTENIDO_APROBADO" || c.state === "CANCELADA";
  const stepIndex = PATH.indexOf(c.state);
  const lastFailure = c.state === "FALLIDA" ? c.last_error_code : null;

  return (
    <div className="detail">
      <header className="page-head">
        <div>
          <h3>{c.name}</h3>
          <p className="muted">
            <StateBadge state={c.state} /> · versión {c.row_version}
            {c.needs_revalidation ? <span className="badge state-vencida"> Requiere revalidación</span> : null}
          </p>
        </div>
        {c.state === "BORRADOR" && !editing ? (
          <button type="button" className="btn" onClick={() => setEditing(true)}>
            Editar brief
          </button>
        ) : null}
      </header>
      {notice ? (
        <p className={`notice notice-${notice.tone}`} role={notice.tone === "error" ? "alert" : "status"}>
          {notice.text}
        </p>
      ) : null}
      {!c.generation_provider ? (
        <p className="notice notice-info">
          Todavía no se ha generado nada en esta campaña. La generación usa el proveedor definido en «Configuración»; sin proveedor configurado no se genera.
        </p>
      ) : c.simulated_generation ? (
        <p className="notice notice-info">
          Generación con el proveedor <strong>simulado</strong> (sin IA externa): estrategia y contenido son de demostración, construidos solo con la base de
          conocimiento aprobada. Registros, costos, verificación de afirmaciones y aprobaciones son reales.
        </p>
      ) : (
        <p className="notice notice-info">Generado con el proveedor «{c.generation_provider}». Toda afirmación comercial se verifica de forma determinista antes de aprobar.</p>
      )}
      {c.needs_revalidation ? (
        <p className="notice notice-error" role="alert">
          Alguna fuente usada cambió ({c.stale_reasons.map((r) => REASON_LABEL[r] ?? r).join(", ")}). No se puede aprobar hasta regenerar con información vigente.
        </p>
      ) : null}
      {lastFailure ? <FailureNotice code={lastFailure} retries={c.retry_count} resume={c.pending_resume ?? null} /> : null}
      {lastFailure ? <FailureDetail events={c.events} /> : null}

      <ol className="stepper" aria-label="Progreso">
        {PATH.map((s, i) => (
          <li key={s} className={i < stepIndex ? "done" : i === stepIndex ? "current" : ""} aria-current={i === stepIndex ? "step" : undefined}>
            {STATE_LABEL[s]}
          </li>
        ))}
      </ol>

      {editing ? (
        <BriefForm
          initial={{ name: c.name, objective: c.objective, audience: c.audience, channels: c.channels, budget_amount: c.budget_amount, budget_currency: c.budget_currency }}
          busy={busy}
          submitLabel="Guardar brief"
          onCancel={() => setEditing(false)}
          onSubmit={(body) => void act(() => run((s) => campaigns.update(s, c.id, body, c.row_version)), "Brief actualizado.")}
        />
      ) : (
        <article className="panel">
          <h3>Brief</h3>
          <dl className="facts">
            <dt>Objetivo</dt>
            <dd>{c.objective || "—"}</dd>
            <dt>Audiencia</dt>
            <dd>{c.audience || "—"}</dd>
            <dt>Canales</dt>
            <dd>{c.channels.map((ch) => CHANNEL_LABEL[ch] ?? ch).join(", ")}</dd>
            <dt>Presupuesto</dt>
            <dd>{money(c)}</dd>
          </dl>
        </article>
      )}

      {!done && c.allowed_commands.length > 0 ? (
        <div className="row actions-bar">
          {c.allowed_commands.map((command) => (
            <button
              key={command}
              type="button"
              className={`btn ${PRIMARY.has(command) ? "btn-primary" : command === "CANCEL" ? "btn-danger" : ""}`}
              disabled={busy}
              onClick={() => {
                if (NEEDS_FEEDBACK.has(command)) setFeedbackFor(command);
                else if (command !== "CANCEL" || window.confirm("¿Cancelar la campaña? No se puede deshacer."))
                  void act(() => run((s) => campaigns.command(s, c.id, command, c.row_version)), `${COMMAND_LABEL[command] ?? command}: hecho.`);
              }}
            >
              {COMMAND_LABEL[command] ?? command}
            </button>
          ))}
        </div>
      ) : null}
      {!done && c.allowed_commands.length === 0 ? <p className="muted">No tienes acciones disponibles en este estado con tu rol.</p> : null}
      {feedbackFor ? (
        <form
          className="panel form"
          onSubmit={(e) => {
            e.preventDefault();
            void act(() => run((s) => campaigns.command(s, c.id, feedbackFor, c.row_version, feedback.trim())), `${COMMAND_LABEL[feedbackFor] ?? feedbackFor}: hecho.`);
          }}
        >
          <label>
            Comentarios (se guardan como dato; no controlan el flujo)
            <textarea value={feedback} onChange={(e) => setFeedback(e.target.value)} rows={3} maxLength={2000} required />
          </label>
          <div className="row">
            <button type="submit" className="btn btn-primary" disabled={busy || !feedback.trim()}>
              Enviar
            </button>
            <button type="button" className="btn" onClick={() => setFeedbackFor(null)}>
              Cancelar
            </button>
          </div>
        </form>
      ) : null}

      <ArtifactsPanel campaign={c} onChanged={() => void load()} />

      <article className="panel">
        <h3>Evidencias y fuentes: información de la base de conocimiento usada</h3>
        {c.kb_refs.length === 0 ? (
          <p className="muted">Se registrará al enviar el brief.</p>
        ) : (
          <ul className="plain">
            {c.kb_refs.map((r) => (
              <li key={r.version_id}>
                {r.kind === "business_profile" ? "Perfil" : r.kind === "service" ? "Servicio" : "Producto"} «{r.key}» · versión {r.version_no}
                {r.stale_reason ? <span className="badge state-vencida"> {REASON_LABEL[r.stale_reason] ?? r.stale_reason}</span> : null}
              </li>
            ))}
          </ul>
        )}
      </article>

      <article className="panel">
        <h3>Seguimiento</h3>
        <ol className="timeline">
          {c.events.map((e) => (
            <li key={e.id}>
              <strong>{COMMAND_LABEL[e.command] ?? e.command.replaceAll("_", " ").toLowerCase()}</strong>
              <span className="muted">
                {" "}
                · {STATE_LABEL[e.from_state] ?? e.from_state} → {STATE_LABEL[e.to_state] ?? e.to_state} · {new Date(e.at).toLocaleString("es")} ·{" "}
                {e.actor.startsWith("system") ? "sistema" : `usuario ${e.actor.slice(5, 13)}`}
              </span>
              {typeof e.payload["feedback"] === "string" ? <div>{e.payload["feedback"]}</div> : null}
              {typeof e.payload["code"] === "string" ? <div className="muted">Código: {e.payload["code"]}</div> : null}
              {typeof e.payload["findings"] === "number" && e.payload["findings"] > 0 ? <div className="muted">Afirmaciones bloqueadas: {e.payload["findings"]}</div> : null}
            </li>
          ))}
          {c.events.length === 0 ? <li className="muted">Sin movimientos todavía.</li> : null}
        </ol>
      </article>
    </div>
  );
}

// ------------------------------------------------------------------ listado
export function CampaignsView() {
  const { run, tenant } = useSession();
  const canWrite = ["editor", "approver", "admin", "owner"].includes(tenant?.role ?? "viewer");
  const [items, setItems] = useState<Campaign[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [manual, setManual] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [stateFilter, setStateFilter] = useState("");
  const [layout, setLayout] = useState<"cards" | "table">("cards");

  const load = useCallback(async () => {
    try {
      setItems(await run((s) => campaigns.list(s)));
      setError(null);
    } catch (e) {
      setError(e);
    }
  }, [run]);
  useEffect(() => {
    setItems(null);
    setOpen(null);
    void load();
  }, [load, tenant?.id]);

  if (error) return <ErrorState error={error} />;
  if (!items) return <Loading label="Cargando campañas…" />;
  if (open) {
    return (
      <section aria-label="Detalle de campaña">
        <button type="button" className="btn btn-quiet" onClick={() => setOpen(null)}>
          <Icon name="back" /> Volver a las campañas
        </button>
        <CampaignView key={open} id={open} onChanged={() => void load()} />
      </section>
    );
  }
  const needle = query.trim().toLocaleLowerCase("es");
  const shown = items.filter(
    (c) => (!stateFilter || c.state === stateFilter) && (!needle || `${c.name} ${c.objective} ${c.audience}`.toLocaleLowerCase("es").includes(needle)),
  );
  const states = [...new Set(items.map((c) => c.state))];
  const channels = (c: Campaign) => c.channels.map((ch) => CHANNEL_LABEL[ch] ?? ch).join(", ");
  const badges = (c: Campaign) => (
    <>
      <StateBadge state={c.state} />
      {c.needs_revalidation ? <span className="badge state-vencida">Revalidar</span> : null}
    </>
  );
  return (
    <section aria-labelledby="camp-title">
      <header className="page-head">
        <div>
          <h2 id="camp-title">Campañas</h2>
          <p className="muted">Seguimiento de cada campaña, con aprobación humana en cada paso crítico.</p>
        </div>
        {canWrite ? (
          <button type="button" className="btn btn-primary" onClick={() => setCreating(true)}>
            <Icon name="plus" /> Nueva campaña
          </button>
        ) : null}
      </header>
      {creating ? (
        <>
          {notice ? <p className="notice notice-error" role="alert">{notice}</p> : null}
          {(() => {
            const create = (body: CampaignInput) => {
              setBusy(true);
              setNotice(null);
              run((s) => campaigns.create(s, body))
                .then((created) => {
                  setCreating(false);
                  setManual(false);
                  setOpen(created.id);
                  return load();
                })
                .catch((e: unknown) => setNotice(describeError(e)))
                .finally(() => setBusy(false));
            };
            return manual ? (
              <BriefForm initial={emptyBrief()} busy={busy} submitLabel="Crear campaña" onCancel={() => { setCreating(false); setManual(false); }} onSubmit={create} />
            ) : (
              <NewCampaignAssistant busy={busy} onCreate={create} onManual={() => setManual(true)} onCancel={() => setCreating(false)} />
            );
          })()}
        </>
      ) : null}
      {items.length === 0 ? (
        <StateMessage title="Aún no hay campañas">{canWrite ? "Crea la primera campaña con su objetivo, audiencia y canales." : "Todavía no hay campañas para mostrar."}</StateMessage>
      ) : (
        <>
          <div className="toolbar">
            <label className="search">
              <span className="sr-only">Buscar campañas</span>
              <Icon name="search" size={16} />
              <input type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Buscar por nombre, objetivo o audiencia" />
            </label>
            <select aria-label="Filtrar por estado" value={stateFilter} onChange={(e) => setStateFilter(e.target.value)}>
              <option value="">Todos los estados</option>
              {states.map((s) => <option key={s} value={s}>{STATE_LABEL[s] ?? s}</option>)}
            </select>
            <div className="segmented" role="group" aria-label="Vista">
              <button type="button" aria-pressed={layout === "cards"} onClick={() => setLayout("cards")}><Icon name="grid" size={15} /> Tarjetas</button>
              <button type="button" aria-pressed={layout === "table"} onClick={() => setLayout("table")}><Icon name="rows" size={15} /> Tabla</button>
            </div>
            <span className="muted small" role="status">{shown.length} de {items.length}</span>
          </div>
          {shown.length === 0 ? (
            <StateMessage
              title="Sin resultados"
              action={<button type="button" className="btn" onClick={() => { setQuery(""); setStateFilter(""); }}>Quitar filtros</button>}
            >
              Ninguna campaña coincide con la búsqueda.
            </StateMessage>
          ) : layout === "cards" ? (
            <ul className="tenant-list">
              {shown.map((c) => (
                <li key={c.id}>
                  <button type="button" className="tenant-card" onClick={() => setOpen(c.id)}>
                    <span className="tenant-name">{c.name}</span>
                    <span className="tenant-meta">{badges(c)}</span>
                    <span>{c.objective || "Sin objetivo definido"}</span>
                    <span className="muted small">{channels(c) || "Sin canales"} · Presupuesto: {money(c)}</span>
                    <span className="card-meta">Actualizada el {new Date(c.updated_at).toLocaleDateString("es")}</span>
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th scope="col">Campaña</th>
                    <th scope="col">Estado</th>
                    <th scope="col">Canales</th>
                    <th scope="col">Presupuesto</th>
                    <th scope="col">Actualizada</th>
                  </tr>
                </thead>
                <tbody>
                  {shown.map((c) => (
                    <tr key={c.id}>
                      <td><button type="button" className="link" onClick={() => setOpen(c.id)}>{c.name}</button></td>
                      <td>{badges(c)}</td>
                      <td>{channels(c)}</td>
                      <td>{money(c)}</td>
                      <td>{new Date(c.updated_at).toLocaleDateString("es")}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </section>
  );
}

const LIMITS: Record<string, [string, string]> = {
  PROVIDER_RATE_LIMITED: ["Límite por minuto del proveedor (temporal)", "Se llenó la ventana de un minuto del plan gratuito."],
  RATE_LIMITED: ["El proveedor pidió esperar (temporal)", "El proveedor respondió 429 e indicó cuánto esperar."],
  PROVIDER_QUOTA: ["Cuota del proveedor", "Cuota diaria del plan gratuito agotada. En fallas anteriores al 9 de diciembre de 2026 este código también se usaba para solicitudes demasiado grandes (ya corregido)."],
  PROVIDER_REQUEST_TOO_LARGE: ["Solicitud demasiado grande para el límite del proveedor", "Ni reduciendo la respuesta cabe en el límite por minuto. Esperar no sirve: hay que reducir la información enviada o usar otro plan."],
  BUDGET: ["Presupuesto interno de IA agotado", "Se alcanzó el límite mensual fijado en Configuración → IA. Lo amplía una persona administradora."],
  BUDGET_NOT_CONFIGURED: ["Sin presupuesto interno de IA para este mes", "Fíjalo en Configuración → IA (persona propietaria o administradora)."],
};

function FailureNotice({ code, retries, resume }: { code: string; retries: number; resume: { reason: string; resume_at: string } | null }) {
  const [title, text] = LIMITS[code] ?? [`Última falla: ${code}`, ""];
  return (
    <div className="notice notice-error" role="status">
      <strong>{title}.</strong> {text}
      {resume ? (
        <div>Reanudación automática programada: {new Date(resume.resume_at).toLocaleString("es", { dateStyle: "medium", timeStyle: "short" })}. Se retoma en el paso interrumpido, sin repetir lo aprobado ni gastar reintentos.</div>
      ) : (
        <div>No hay reanudación automática programada.</div>
      )}
      <div className="small">{retries}/3 reintentos manuales usados.</div>
    </div>
  );
}
