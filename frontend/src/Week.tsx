import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import {
  campaigns, crm, describeError, newKey, packages, publications,
  type Campaign, type CrmPipeline, type IntakeProposal, type Publication, type Readiness,
} from "./api";
import { CHANNEL_LABEL } from "./channels";
import { Loading } from "./components";
import { PackageReview } from "./PackageReview";
import { ErrorState } from "./Screens";
import { useSession } from "./session";
import { Badge, PageHeader, type BadgeTone } from "./ui";
import type { View } from "./views";

export const WORKING = new Set(["GENERANDO_ESTRATEGIA", "GENERANDO_CONTENIDO", "VALIDANDO_AFIRMACIONES"]);
const POLL_MS = 4000;
const day = new Intl.DateTimeFormat("es", { weekday: "long", day: "numeric", month: "long" });

/** Fecha sin hora («2027-01-11») sin desplazarla por la zona horaria. */
function plainDate(value: string): string {
  return day.format(new Date(`${value}T12:00:00`));
}

function status(c: Campaign, canApprove: boolean, me: string | undefined): [string, BadgeTone, string] {
  if (WORKING.has(c.state)) return ["Preparándose", "accent", "Ver avance"];
  if (c.state === "CONTENIDO_EN_REVISION") return canApprove && c.created_by !== me ? ["Lista para que la revises", "attention", "Revisar"] : ["Espera aprobación de otra persona", "attention", "Ver"];
  if (c.state === "CONTENIDO_APROBADO") return ["Aprobada", "ok", "Abrir"];
  if (c.state === "CANCELADA") return ["Cancelada", "muted", "Ver"];
  return ["Necesita tu ayuda", "danger", "Ver qué pasó"];
}

type Missing = { text: string; why: string; view: View; action: string; blocks: boolean };

function missingOf(r: Readiness): Missing[] {
  const list: Missing[] = [];
  if (r.offers === 0) list.push({ text: "Aprueba al menos un producto o servicio", why: "La IA solo escribe con información aprobada.", view: "catalog", action: "Ir a productos", blocks: true });
  if (r.ai === "sin_configurar") list.push({ text: "Elige el proveedor de IA", why: "Sin él no se puede generar nada.", view: "settings", action: "Configurar", blocks: true });
  if (!r.budget) list.push({ text: "Fija el presupuesto de IA de este mes", why: "Es un tope de uso y se renueva cada mes.", view: "settings", action: "Fijar", blocks: true });
  if (!r.profile) list.push({ text: "Aprueba la información de tu empresa", why: "Da el tono y el público a los textos.", view: "profile", action: "Completar", blocks: false });
  if (!r.brand_kit) list.push({ text: "Aprueba tu kit de marca", why: "Sin colores y tipografía se preparan los textos, pero no las imágenes.", view: "studio", action: "Crear kit", blocks: false });
  return list;
}

/** Una frase -> resumen de lo entendido -> la campaña se prepara entera. */
function Ask({ blocked, onPrepared }: { blocked: boolean; onPrepared: (id: string) => void }) {
  const { run } = useSession();
  const [text, setText] = useState("");
  const [productId, setProductId] = useState("");
  const [startDate, setStartDate] = useState("");
  const [proposal, setProposal] = useState<IntakeProposal | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const key = useRef(newKey()); // un doble clic o un reintento no crea dos campañas

  async function understand(product = productId, date = startDate) {
    setBusy(true);
    setError(null);
    try {
      setProposal(await run((s) => campaigns.intake(s, { text: text.trim(), ...(product ? { product_version_id: product } : {}), ...(date ? { start_date: date } : {}) })));
      key.current = newKey();
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(false);
    }
  }

  async function prepare(p: IntakeProposal) {
    setBusy(true);
    setError(null);
    try {
      const created = await run((s) =>
        packages.prepare(s, { name: p.name, objective: p.objective, audience: p.audience, channels: p.channels, budget_amount: null, budget_currency: null, event_date: p.start_date }, key.current),
      );
      onPrepared(created.id);
    } catch (e) {
      setError(describeError(e));
      setBusy(false);
    }
  }

  const product = proposal?.questions.find((q) => q.key === "product");
  const asksDate = proposal?.questions.some((q) => q.key === "start_date");
  return (
    <div className="panel ask">
      <form
        className="ask"
        onSubmit={(e: FormEvent) => {
          e.preventDefault();
          if (text.trim()) void understand();
        }}
      >
        <h2 id="week-title"><label htmlFor="ask-text">¿Qué quieres vender?</label></h2>
        <textarea
          id="ask-text"
          value={text}
          maxLength={1000}
          rows={2}
          placeholder="Ej.: Quiero llenar el programa de IA Estratégica, empieza el 11 de enero"
          onChange={(e) => {
            setText(e.target.value);
            setProposal(null);
            setProductId("");
            setStartDate("");
          }}
        />
        {!proposal ? (
          <div className="row">
            <button type="submit" className="btn btn-primary" disabled={busy || blocked || !text.trim()}>{busy ? "Leyendo…" : "Continuar"}</button>
            {blocked ? <span className="muted">Primero completa lo que falta aquí abajo.</span> : null}
          </div>
        ) : null}
      </form>
      {error ? <p className="notice notice-error" role="alert">{error}</p> : null}
      {proposal ? (
        <section className="ask" aria-label="Lo que se va a preparar">
          {product ? (
            <label>
              {product.prompt}
              <select
                value={productId}
                disabled={busy}
                onChange={(e) => {
                  setProductId(e.target.value);
                  if (e.target.value) void understand(e.target.value);
                }}
              >
                <option value="">Elige una opción…</option>
                {product.options.map((o) => <option key={o.version_id} value={o.version_id}>{o.title}</option>)}
              </select>
            </label>
          ) : null}
          {asksDate ? (
            <label>
              ¿Cuándo empieza? (opcional)
              <input type="date" value={startDate} disabled={busy} onChange={(e) => { setStartDate(e.target.value); if (e.target.value) void understand(productId, e.target.value); }} />
            </label>
          ) : null}
          {proposal.ready ? (
            <>
              <dl className="facts">
                <dt>Vas a promocionar</dt>
                <dd>{proposal.product?.title}</dd>
                <dt>Para</dt>
                <dd>{proposal.audience}{proposal.audience_source === "supuesto" ? " (es una suposición: revísala)" : ""}</dd>
                <dt>En</dt>
                <dd>{proposal.channels.map((c) => CHANNEL_LABEL[c] ?? c).join(", ")}</dd>
                {proposal.start_date ? <><dt>Empieza</dt><dd>{plainDate(proposal.start_date)}</dd></> : null}
              </dl>
              <div className="row">
                <button type="button" className="btn btn-primary" disabled={busy || blocked} onClick={() => void prepare(proposal)}>{busy ? "Un momento…" : "Preparar todo"}</button>
                <span className="muted">Estrategia, textos, imágenes y fechas. Nada se publica sin aprobación.</span>
              </div>
            </>
          ) : null}
        </section>
      ) : null}
    </div>
  );
}

type Data = { ready: Readiness; list: Campaign[]; posts: Publication[]; followups: CrmPipeline["followups"] };

export function WeekView({ onNavigate }: { onNavigate: (view: View) => void }) {
  const { run, tenant, me } = useSession();
  const [data, setData] = useState<Data | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [open, setOpen] = useState<string | null>(null);
  const role = tenant?.role ?? "viewer";
  const canApprove = role === "owner" || role === "approver";

  const load = useCallback(async () => {
    const [ready, list, calendar, pipeline] = await Promise.all([
      run((s) => packages.readiness(s)),
      run((s) => campaigns.list(s)),
      run((s) => publications.calendar(s)).catch(() => null),
      run((s) => crm.pipeline(s)).catch(() => null),
    ]);
    const until = Date.now() + 7 * 86_400_000;
    setData({
      ready,
      list: list.filter((c) => c.autopilot && c.state !== "CANCELADA"),
      posts: (calendar?.items ?? [])
        .filter((p) => p.status === "programada" && new Date(p.scheduled_at).getTime() <= until)
        .sort((a, b) => a.scheduled_at.localeCompare(b.scheduled_at)),
      followups: (pipeline?.followups ?? []).filter((f) => new Date(f.due_at).getTime() <= until),
    });
  }, [run]);

  useEffect(() => {
    load().catch((e: unknown) => setError(e));
  }, [load]);
  const working = data?.list.some((c) => WORKING.has(c.state)) ?? false;
  useEffect(() => {
    if (!working || open) return;
    const timer = window.setInterval(() => void load().catch(() => undefined), POLL_MS);
    return () => window.clearInterval(timer);
  }, [working, open, load]);

  if (error) return <ErrorState error={error} />;
  if (!data) return <Loading label="Cargando tu semana…" />;
  if (open) {
    return (
      <PackageReview
        key={open}
        id={open}
        onNavigate={onNavigate}
        onBack={() => {
          setOpen(null);
          setData(null); // el estado pudo cambiar en la revisión
          window.scrollTo(0, 0);
          load().catch((e: unknown) => setError(e));
        }}
      />
    );
  }

  const missing = missingOf(data.ready);
  const blocked = missing.some((m) => m.blocks);
  return (
    <section aria-labelledby={role === "viewer" ? "week-view-title" : "week-title"}>
      {role === "viewer" ? <PageHeader id="week-view-title" title="Tu semana" /> : <Ask blocked={blocked} onPrepared={setOpen} />}

      {missing.length > 0 ? (
        <article className="panel">
          <h3>{blocked ? "Para empezar te falta" : "Para mejorar el resultado"}</h3>
          <ul className="setup">
            {missing.map((m) => (
              <li key={m.text}>
                <span><strong>{m.text}</strong><br /><span className="muted">{m.why}</span></span>
                <button type="button" className={`btn ${m.blocks ? "btn-primary" : ""}`} onClick={() => onNavigate(m.view)}>{m.action}</button>
              </li>
            ))}
          </ul>
        </article>
      ) : null}

      {data.list.length > 0 ? (
        <article className="panel">
          <h3>Tus campañas</h3>
          <ul className="week-list">
            {data.list.map((c) => {
              const [label, tone, action] = status(c, canApprove, me?.user_id);
              return (
                <li key={c.id}>
                  <span className="what"><strong>{c.name}</strong><span className="muted small">{c.channels.map((x) => CHANNEL_LABEL[x] ?? x).join(", ")}</span></span>
                  <Badge tone={tone}>{label}</Badge>
                  <button type="button" className={`btn ${action === "Revisar" ? "btn-primary" : ""}`} aria-label={`${action}: ${c.name}`} onClick={() => setOpen(c.id)}>{action}</button>
                </li>
              );
            })}
          </ul>
        </article>
      ) : null}

      <div className="week-grid">
        <article className="panel">
          <h3>Sale en los próximos 7 días</h3>
          {data.posts.length === 0 ? <p className="muted">Nada programado todavía.</p> : (
            <ul className="week-list">
              {data.posts.map((p) => (
                <li key={p.id}>
                  <span className="what"><strong>{day.format(new Date(p.scheduled_at))}</strong><span className="muted small">{CHANNEL_LABEL[p.channel]} · {p.campaign_name}</span></span>
                  {p.mode === "REAL" ? null : <Badge tone="muted">Simulada</Badge>}
                </li>
              ))}
            </ul>
          )}
          <button type="button" className="link" onClick={() => onNavigate("calendar")}>Ver calendario</button>
        </article>
        <article className="panel">
          <h3>Clientes por atender</h3>
          {data.followups.length === 0 ? <p className="muted">Sin seguimientos para esta semana.</p> : (
            <ul className="week-list">
              {data.followups.map((f) => (
                <li key={f.id}><span className="what"><strong>{f.contact_name}</strong><span className="muted small">{f.body}</span></span><span className="muted small">{day.format(new Date(f.due_at))}</span></li>
              ))}
            </ul>
          )}
          <button type="button" className="link" onClick={() => onNavigate("crm")}>Ver clientes</button>
        </article>
      </div>
    </section>
  );
}
