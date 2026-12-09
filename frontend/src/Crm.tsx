// CRM: embudo, contactos sin duplicados, historial y siguiente paso explicado. Nada contacta a nadie.
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { crm, describeError, type CrmContact, type CrmPipeline } from "./api";
import { Loading } from "./components";
import { CrmImport } from "./CrmImport";
import { QuotesPanel } from "./Quotes";
import { useSession } from "./session";

const STAGE: Record<string, string> = {
  nuevo: "Nuevo", calificado: "Calificado", propuesta: "Propuesta", negociacion: "Negociación", ganado: "Ganado", perdido: "Perdido",
};
const LEVEL: Record<string, string> = { caliente: "Caliente", tibio: "Tibio", frio: "Frío" };
const when = (iso: string) => new Date(iso).toLocaleString("es", { dateStyle: "medium", timeStyle: "short" });
const money = (v: Record<string, string>) => Object.entries(v).map(([c, a]) => `${Number(a).toLocaleString("es")} ${c}`).join(" · ");

export function CrmView() {
  const { run, tenant } = useSession();
  const [data, setData] = useState<CrmPipeline | null>(null);
  const [open, setOpen] = useState<CrmContact | null>(null);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const canWrite = tenant?.role !== "viewer";

  const load = useCallback(async () => setData(await run((s) => crm.pipeline(s))), [run]);
  useEffect(() => { void load().catch((e: unknown) => setError(describeError(e))); }, [load, tenant?.id]);

  async function act(work: () => Promise<string | void>) {
    setBusy(true); setError(""); setNote("");
    try {
      const msg = await work();
      if (msg) setNote(msg);
      await load();
      if (open) setOpen(await run((s) => crm.contact(s, open.id)));
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(false);
    }
  }
  const show = (id: string) => void act(async () => { setOpen(await run((s) => crm.contact(s, id))); });

  function addContact(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const f = new FormData(form);
    void act(async () => {
      const c = await run((s) => crm.createContact(s, {
        name: String(f.get("name")), email: String(f.get("email") || "") || null, phone: String(f.get("phone") || "") || null,
        organization: String(f.get("organization") || ""), consent: String(f.get("consent")) as "desconocido",
      }));
      const title = String(f.get("title") || "").trim();
      if (title) await run((s) => crm.createOpportunity(s, { contact_id: c.id, title }));
      form.reset();
      setOpen(await run((s) => crm.contact(s, c.id)));
      return c.duplicate ? "Ese contacto ya existía (mismo teléfono o correo): se abrió el existente." : "Contacto creado.";
    });
  }

  if (!data) return error ? <p className="notice notice-error" role="alert">{error}</p> : <Loading />;
  return (
    <>
      <div className="page-head">
        <div>
          <h2>CRM</h2>
          <p className="muted">Embudo comercial con historial. La puntuación muestra de dónde sale cada punto; el siguiente paso es una sugerencia y nunca contacta a nadie.</p>
        </div>
      </div>
      {error ? <p className="notice notice-error" role="alert">{error}</p> : null}
      {note ? <p className="notice notice-info" role="status">{note}</p> : null}
      <div className="crm-board">
        {data.stages.map((stage) => (
          <section key={stage} className="panel crm-column" aria-label={STAGE[stage]}>
            <h3>{STAGE[stage]} <span className="muted small">{data.totals[stage]?.count ?? 0}</span></h3>
            {Object.keys(data.totals[stage]?.value ?? {}).length ? <p className="muted small">{money(data.totals[stage]!.value)}</p> : null}
            <ul className="crm-cards">
              {data.opportunities.filter((o) => o.stage === stage).map((o) => (
                <li key={o.id}>
                  <button type="button" className="link" onClick={() => show(o.contact_id)}>{o.contact_name}</button>
                  {o.synthetic ? <span className="badge">SIMULADO</span> : null}
                  <div className="small">{o.title}</div>
                  <div className="muted small">{o.assessment.score}/100 · {LEVEL[o.assessment.level]}</div>
                </li>
              ))}
            </ul>
          </section>
        ))}
      </div>
      {data.followups.length ? (
        <section className="panel">
          <h3>Seguimientos pendientes ({data.followups.length})</h3>
          <ul>{data.followups.map((f) => <li key={f.id}><button type="button" className="link" onClick={() => show(f.contact_id)}>{f.contact_name}</button> · {when(f.due_at)} · {f.body}</li>)}</ul>
        </section>
      ) : null}
      {open ? <ContactPanel contact={open} canWrite={canWrite} busy={busy} act={act} /> : null}
      {canWrite ? (
        <section className="panel">
          <h3>Nuevo contacto</h3>
          <form className="row wrap" onSubmit={addContact}>
            <label>Nombre<input name="name" required maxLength={120} /></label>
            <label>Correo<input name="email" type="email" maxLength={200} /></label>
            <label>Teléfono (+prefijo)<input name="phone" maxLength={30} placeholder="+52…" /></label>
            <label>Organización<input name="organization" maxLength={160} /></label>
            <label>Consentimiento
              <select name="consent" defaultValue="desconocido">
                <option value="desconocido">Desconocido</option><option value="otorgado">Otorgado</option><option value="rechazado">Rechazado</option>
              </select>
            </label>
            <label>Oportunidad (opcional)<input name="title" maxLength={160} /></label>
            <button type="submit" className="btn btn-primary" disabled={busy}>Guardar</button>
          </form>
        </section>
      ) : null}
      {canWrite ? <CrmImport onDone={load} /> : null}
    </>
  );
}

function ContactPanel({ contact, canWrite, busy, act }: { contact: CrmContact; canWrite: boolean; busy: boolean; act: (w: () => Promise<string | void>) => Promise<void> }) {
  const { run } = useSession();
  const [body, setBody] = useState("");
  const [kind, setKind] = useState("nota");
  const [due, setDue] = useState("");

  function log(e: FormEvent) {
    e.preventDefault();
    void act(async () => {
      await run((s) => crm.addActivity(s, { contact_id: contact.id, opportunity_id: contact.opportunities[0]?.id ?? null, kind, body, due_at: kind === "seguimiento" && due ? new Date(due).toISOString() : null }));
      setBody("");
      return "Registrado en el historial.";
    });
  }
  function stage(id: string, next: string) {
    const reason = next === "perdido" ? window.prompt("Motivo de pérdida (obligatorio)")?.trim() : undefined;
    if (next === "perdido" && (!reason || reason.length < 3)) return;
    void act(async () => { await run((s) => crm.stage(s, id, next, reason ?? null)); return `Etapa: ${STAGE[next]}.`; });
  }

  return (
    <section className="panel" aria-label="Ficha del contacto">
      <h3>{contact.name} {contact.synthetic ? <span className="badge">SIMULADO</span> : null}</h3>
      <p className="muted small">
        {[contact.organization, contact.email, contact.phone].filter(Boolean).join(" · ") || "Sin datos de contacto"} · origen {contact.source} · consentimiento {contact.consent}
      </p>
      {contact.opportunities.map((o) => (
        <article key={o.id} className="crm-opportunity">
          <h4>{o.title} · {STAGE[o.stage]}{o.lost_reason ? ` (${o.lost_reason})` : ""}</h4>
          <p><strong>{o.assessment.score}/100 · {LEVEL[o.assessment.level]}</strong> · Siguiente paso sugerido: {o.assessment.next_step}</p>
          {o.assessment.objections?.length ? (
            <ul className="small">{o.assessment.objections.map(([kind, words, guide]) => <li key={kind}><strong>Objeción ({kind}):</strong> «{words}». {guide}</li>)}</ul>
          ) : null}
          <ul className="small">{o.assessment.points.map((p: { points: number; reason: string }, i: number) => <li key={i}>{p.points > 0 ? "+" : ""}{p.points} · {p.reason}</li>)}</ul>
          {canWrite && !["ganado", "perdido"].includes(o.stage) ? (
            <div className="row wrap">
              {Object.keys(STAGE).filter((s) => s !== o.stage).map((s) => (
                <button key={s} type="button" className="btn small" disabled={busy} onClick={() => stage(o.id, s)}>{STAGE[s]}</button>
              ))}
            </div>
          ) : null}
          <QuotesPanel opportunityId={o.id} closed={["ganado", "perdido"].includes(o.stage)} onChange={async () => { await act(async () => undefined); }} />
        </article>
      ))}
      {contact.pending_followups.length ? (
        <>
          <h4>Seguimientos pendientes</h4>
          <ul>{contact.pending_followups.map((f: CrmContact["pending_followups"][number]) => (
            <li key={f.id}>{when(f.due_at)} · {f.body}{" "}
              {canWrite ? <button type="button" className="btn small" disabled={busy} onClick={() => void act(async () => { await run((s) => crm.addActivity(s, { contact_id: contact.id, opportunity_id: f.opportunity_id, kind: "seguimiento_hecho", body: `Hecho: ${f.body}`, ref_id: f.id })); return "Seguimiento completado."; })}>Marcar hecho</button> : null}
            </li>
          ))}</ul>
        </>
      ) : null}
      {canWrite ? (
        <form className="row wrap" onSubmit={log}>
          <select value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Tipo de actividad">
            <option value="nota">Nota</option><option value="llamada">Llamada</option><option value="reunion">Reunión</option>
            <option value="mensaje">Mensaje</option><option value="seguimiento">Seguimiento</option>
          </select>
          {kind === "seguimiento" ? <input type="datetime-local" required value={due} onChange={(e) => setDue(e.target.value)} aria-label="Fecha del seguimiento" /> : null}
          <input value={body} onChange={(e) => setBody(e.target.value)} maxLength={2000} required placeholder="Qué pasó o qué hay que hacer" aria-label="Detalle" />
          <button type="submit" className="btn" disabled={busy || !body.trim()}>Registrar</button>
        </form>
      ) : null}
      {contact.conversation.length ? (
        <details><summary>Conversación ({contact.conversation.length} mensajes)</summary>
          <ol className="chat">{contact.conversation.map((m: CrmContact["conversation"][number], i: number) => <li key={i} className={`msg msg-${m.role}`}><strong>{m.role}</strong> {m.body}</li>)}</ol>
        </details>
      ) : null}
      <h4>Historial</h4>
      <ul className="small">{contact.activities.map((a: CrmContact["activities"][number]) => <li key={a.id}>{when(a.created_at)} · {a.kind} · {a.body}</li>)}</ul>
    </section>
  );
}
