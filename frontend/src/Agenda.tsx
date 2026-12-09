// Agenda interna: citas y seguimientos del CRM. No crea nada en calendarios externos;
// el archivo .ics es para que cada persona lo importe en su propio calendario si quiere.
import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { crm, describeError, sales, saveBlob, type AgendaData, type CrmPipeline } from "./api";
import { Loading } from "./components";
import { useSession } from "./session";

const KIND: Record<string, string> = { llamada: "Llamada", videollamada: "Videollamada", reunion: "Reunión", visita: "Visita" };
const STATUS: Record<string, string> = { programada: "Programada", realizada: "Realizada", cancelada: "Cancelada", no_asistio: "No asistió" };
const day = (iso: string) => new Date(iso).toLocaleDateString("es", { weekday: "long", day: "numeric", month: "long" });
const hour = (iso: string) => new Date(iso).toLocaleTimeString("es", { hour: "2-digit", minute: "2-digit" });

type Entry = { key: string; at: string; node: ReactNode };

export function AgendaView() {
  const { run, tenant } = useSession();
  const canWrite = tenant?.role !== "viewer";
  const [data, setData] = useState<AgendaData | null>(null);
  const [pipe, setPipe] = useState<CrmPipeline | null>(null);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => setData(await run((s) => sales.agenda(s, 30))), [run]);
  useEffect(() => {
    void load().catch((e: unknown) => setError(describeError(e)));
    if (canWrite) void run((s) => crm.pipeline(s)).then(setPipe).catch(() => undefined);
  }, [load, run, canWrite, tenant?.id]);

  async function act(work: () => Promise<unknown>, done: string) {
    setBusy(true); setError(""); setNote("");
    try { await work(); await load(); setNote(done); } catch (e) { setError(describeError(e)); } finally { setBusy(false); }
  }
  function schedule(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const f = new FormData(form);
    const opp = pipe?.opportunities.find((o) => o.id === f.get("opportunity"));
    if (!opp) return;
    const start = new Date(String(f.get("start")));
    const end = new Date(start.getTime() + Number(f.get("minutes")) * 60000);
    void act(async () => {
      await run((s) => sales.createAppointment(s, {
        contact_id: opp.contact_id, opportunity_id: opp.id, title: String(f.get("title")), kind: String(f.get("kind")),
        starts_at: start.toISOString(), ends_at: end.toISOString(), location: String(f.get("location") || ""), notes: "",
      }));
      form.reset();
    }, "Cita agendada en la agenda interna.");
  }
  function close(id: string, status: string) {
    const outcome = status === "cancelada" ? null : window.prompt("Resultado de la cita (obligatorio)")?.trim() ?? "";
    if (status !== "cancelada" && (!outcome || outcome.length < 2)) return;
    const follow = status === "cancelada" ? null : Number(window.prompt("¿Seguimiento en cuántos días? (vacío = ninguno)") || 0) || null;
    void act(() => run((s) => sales.appointmentStatus(s, id, status, outcome, follow)), "Cita actualizada y registrada en el historial.");
  }

  if (!data) return error ? <p className="notice notice-error" role="alert">{error}</p> : <Loading />;
  const entries: Entry[] = [
    ...data.appointments.map((a) => ({
      key: a.id, at: a.starts_at, node: (
        <li key={a.id} className={`agenda-item agenda-${a.status}`}>
          <span className="agenda-time">{hour(a.starts_at)}–{hour(a.ends_at)}</span>
          <div>
            <strong>{a.title}</strong> · {KIND[a.kind]} con {a.contact_name} {a.synthetic ? <span className="badge">SIMULADO</span> : null}
            <div className="muted small">{STATUS[a.status]}{a.location ? ` · ${a.location}` : ""}{a.outcome ? ` · ${a.outcome}` : ""}</div>
          </div>
          <span className="row wrap">
            <button type="button" className="btn small" onClick={() => void run((s) => sales.ics(s, a.id)).then((b) => saveBlob(b, "cita.ics")).catch((e: unknown) => setError(describeError(e)))}>.ics</button>
            {canWrite && a.status === "programada" ? (
              <>
                <button type="button" className="btn small" disabled={busy} onClick={() => close(a.id, "realizada")}>Realizada</button>
                <button type="button" className="btn small" disabled={busy} onClick={() => close(a.id, "no_asistio")}>No asistió</button>
                <button type="button" className="btn small" disabled={busy} onClick={() => close(a.id, "cancelada")}>Cancelar</button>
              </>
            ) : null}
          </span>
        </li>
      ),
    })),
    ...data.followups.map((f) => ({
      key: f.id, at: f.due_at, node: (
        <li key={f.id} className="agenda-item agenda-followup">
          <span className="agenda-time">{hour(f.due_at)}</span>
          <div>
            Seguimiento: {f.body} · {f.contact_name}
            {f.overdue ? <span className="badge state-vencida">Vencido</span> : null}
          </div>
          <span className="muted small">se cierra en la ficha del CRM</span>
        </li>
      ),
    })),
  ].sort((a, b) => a.at.localeCompare(b.at));
  const byDay = new Map<string, Entry[]>();
  for (const e of entries) byDay.set(day(e.at), [...(byDay.get(day(e.at)) ?? []), e]);
  const open = pipe?.opportunities.filter((o) => !["ganado", "perdido"].includes(o.stage)) ?? [];

  return (
    <>
      <div className="page-head">
        <div>
          <h2>Agenda</h2>
          <p className="muted">Citas y seguimientos de los próximos 30 días (y la última semana). Es interna: no se crean reuniones en calendarios externos ni se avisa al cliente.</p>
        </div>
      </div>
      {error ? <p className="notice notice-error" role="alert">{error}</p> : null}
      {note ? <p className="notice notice-info" role="status">{note}</p> : null}
      {byDay.size === 0 ? <p className="muted">Sin citas ni seguimientos en este periodo.</p> : null}
      {[...byDay.entries()].map(([label, items]) => (
        <section key={label} className="panel agenda-day">
          <h3>{label}</h3>
          <ul className="agenda-list">{items.map((i) => i.node)}</ul>
        </section>
      ))}
      {canWrite ? (
        <section className="panel">
          <h3>Agendar cita</h3>
          {open.length === 0 ? <p className="muted small">Primero crea una oportunidad abierta en el CRM.</p> : (
            <form className="row wrap" onSubmit={schedule}>
              <label>Oportunidad
                <select name="opportunity" required>{open.map((o) => <option key={o.id} value={o.id}>{o.contact_name} · {o.title}</option>)}</select>
              </label>
              <label>Título<input name="title" required minLength={2} maxLength={160} /></label>
              <label>Tipo<select name="kind">{Object.entries(KIND).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
              <label>Inicio<input name="start" type="datetime-local" required /></label>
              <label>Duración
                <select name="minutes" defaultValue="30"><option value="15">15 min</option><option value="30">30 min</option><option value="60">1 h</option><option value="90">1 h 30</option><option value="120">2 h</option></select>
              </label>
              <label>Lugar o enlace<input name="location" maxLength={300} /></label>
              <button type="submit" className="btn btn-primary" disabled={busy}>Agendar</button>
            </form>
          )}
        </section>
      ) : null}
    </>
  );
}
