import { useCallback, useEffect, useState, type FormEvent } from "react";
import { describeError, publications, type CalendarData, type Publication, type PublicationEvent } from "./api";
import { Loading, StateMessage } from "./components";
import { ErrorState } from "./Screens";
import { useSession } from "./session";

const CHANNEL: Record<string, string> = { instagram: "Instagram", facebook: "Facebook" };
const FORMAT: Record<string, string> = {
  post_cuadrado: "Post cuadrado", post_vertical: "Post vertical", anuncio_horizontal: "Anuncio horizontal", carrusel: "Carrusel",
};
const STATUS: Record<Publication["status"], [string, string]> = {
  programada: ["Programada", "state-programada"],
  publicada: ["Publicada en DEMO", "state-vigente"],
  cancelada: ["Cancelada", "state-sustituida"],
  fallida: ["Fallida", "state-vencida"],
};
const EVENT: Record<string, string> = {
  programada: "Programada", reprogramada: "Reprogramada", cancelada: "Cancelada", reintento: "Reintento",
  publicada: "Publicada en DEMO", fallida: "Fallida",
};
const REASON: Record<string, string> = {
  content_not_approved: "el contenido ya no está aprobado",
  claims_not_verified: "el contenido ya no supera la verificación",
  content_changed: "el contenido cambió",
  render_not_approved: "la pieza ya no está aprobada",
  scheduler_without_access: "quien la programó ya no tiene acceso",
};
const when = (iso: string) => new Date(iso).toLocaleString("es", { dateStyle: "medium", timeStyle: "short" });
/** Valor para <input type="datetime-local"> en la hora local del navegador. */
const localValue = (date: Date) => new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);

function Row({ item, canWrite, busy, onCancel, onReschedule }: {
  item: Publication; canWrite: boolean; busy: boolean;
  onCancel: () => void; onReschedule: (iso: string) => void;
}) {
  const { run } = useSession();
  const [events, setEvents] = useState<PublicationEvent[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [moving, setMoving] = useState(false);
  const [value, setValue] = useState(() => localValue(new Date(item.scheduled_at)));
  const [label, tone] = STATUS[item.status];

  const loadHistory = useCallback(
    () => run((s) => publications.events(s, item.id)).then(setEvents).catch((e: unknown) => setProblem(describeError(e))),
    [run, item.id],
  );
  const open = events !== null;
  useEffect(() => {
    if (open) void loadHistory();
    // se recarga cuando cambia el estado de la publicación
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [item.status, item.attempts, item.scheduled_at]);

  return (
    <li className="panel publication">
      <div className="publication-head">
        <div>
          <strong>{item.campaign_name}</strong>
          <p className="muted small">{CHANNEL[item.channel]} · {when(item.scheduled_at)}</p>
        </div>
        <span className="row wrap"><span className="badge state-demo">DEMO</span><span className={`badge ${tone}`}>{label}</span></span>
      </div>
      {item.attempts > 0 && item.status === "programada" ? <p className="small">Reintento {item.attempts} de 3 pendiente.</p> : null}
      {item.last_error ? <p className="small">Motivo: {REASON[item.last_error] ?? item.last_error}.</p> : null}
      {item.external_ref ? <p className="muted small">Referencia simulada: <code>{item.external_ref}</code>. No se publicó en ninguna red.</p> : null}
      {problem ? <p className="notice notice-error" role="alert">{problem}</p> : null}
      <div className="row wrap">
        <button type="button" className="btn small" aria-expanded={open} onClick={() => (open ? setEvents(null) : void loadHistory())}>
          {open ? "Ocultar historial" : "Ver historial"}
        </button>
        {canWrite && item.status === "programada" ? (
          <>
            <button type="button" className="btn small" aria-expanded={moving} onClick={() => setMoving((m) => !m)}>Reprogramar</button>
            <button type="button" className="btn btn-danger small" disabled={busy}
              onClick={() => { if (window.confirm("¿Cancelar esta publicación?")) onCancel(); }}>Cancelar publicación</button>
          </>
        ) : null}
      </div>
      {moving && item.status === "programada" ? (
        <form className="row" onSubmit={(e) => { e.preventDefault(); onReschedule(new Date(value).toISOString()); setMoving(false); }}>
          <label className="field">Nueva fecha y hora<input type="datetime-local" value={value} onChange={(e) => setValue(e.target.value)} required /></label>
          <button type="submit" className="btn btn-primary" disabled={busy}>Guardar fecha</button>
        </form>
      ) : null}
      {events ? (
        <ol className="timeline">
          {events.map((e) => (
            <li key={e.id}>
              <strong>{EVENT[e.event] ?? e.event}</strong>
              <span className="muted"> · {when(e.at)} · {e.actor_user_id ? `usuario ${e.actor_user_id.slice(0, 8)}` : "sistema"}</span>
              {e.event === "fallida" || e.event === "reintento" ? <div className="small">{REASON[e.detail ?? ""] ?? e.detail}</div> : null}
            </li>
          ))}
        </ol>
      ) : null}
    </li>
  );
}

export function CalendarView({ onNavigate }: { onNavigate: (view: "studio" | "campaigns") => void }) {
  const { run, tenant } = useSession();
  const role = tenant?.role ?? "viewer";
  const canWrite = role !== "viewer";
  const canPause = role === "owner" || role === "admin";
  const [data, setData] = useState<CalendarData | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [render, setRender] = useState("");
  const [channel, setChannel] = useState<"instagram" | "facebook">("instagram");
  const [date, setDate] = useState(() => localValue(new Date(Date.now() + 2 * 60_000)));
  const [filter, setFilter] = useState("");

  const load = useCallback(async () => {
    try {
      setData(await run((s) => publications.calendar(s)));
      setError(null);
    } catch (e) {
      setError(e);
    }
  }, [run]);

  // La cola publica en segundo plano: la vista se actualiza sola mientras está abierta.
  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), 15_000);
    return () => window.clearInterval(timer);
  }, [load]);

  async function act(task: () => Promise<unknown>, done: string) {
    setBusy(true);
    setNotice(null);
    try {
      await task();
      setNotice({ tone: "ok", text: done });
      await load();
    } catch (e) {
      setNotice({ tone: "error", text: describeError(e) });
    } finally {
      setBusy(false);
    }
  }

  if (error && !data) return <ErrorState error={error} />;
  if (!data) return <Loading label="Cargando el calendario…" />;

  const chosen = render || data.schedulable[0]?.render_id || "";
  const shown = data.items.filter((i) => !filter || i.status === filter);
  const ordered = [...shown].sort((a, b) => a.scheduled_at.localeCompare(b.scheduled_at));
  const days = [...new Set(ordered.map((i) => new Date(i.scheduled_at).toLocaleDateString("es", { weekday: "long", day: "numeric", month: "long", year: "numeric" })))];

  function submit(event: FormEvent) {
    event.preventDefault();
    void act(
      () => run((s) => publications.schedule(s, { render_id: chosen, channel, scheduled_at: new Date(date).toISOString() })),
      "Publicación programada. Si ya existía para esa pieza y canal, no se duplica.",
    );
  }

  return (
    <section aria-labelledby="cal-title">
      <header className="page-head">
        <div>
          <h2 id="cal-title">Calendario editorial</h2>
          <p className="muted">Solo piezas aprobadas y con contenido vigente. Se revisa de nuevo justo antes de publicar.</p>
        </div>
        {canPause ? (
          <button type="button" className={`btn ${data.paused ? "btn-primary" : ""}`} disabled={busy}
            onClick={() => void act(() => run((s) => publications.pause(s, !data.paused)), data.paused ? "Automatización reanudada." : "Automatización en pausa.")}>
            {data.paused ? "Reanudar automatización" : "Pausar automatización"}
          </button>
        ) : null}
      </header>
      <p className="notice notice-info"><strong>Modo DEMO:</strong> nada se publica en Instagram ni Facebook. No hay cuentas de Meta conectadas.</p>
      {data.paused ? <p className="notice notice-error" role="status">Automatización en pausa: no se ejecutará ninguna publicación de esta empresa.</p> : null}
      {!data.worker_running ? <p className="notice notice-error" role="status">La cola de publicaciones no está activa en este entorno.</p> : null}
      {error ? <p className="notice notice-error" role="alert">No se pudo actualizar: {describeError(error)}</p> : null}
      <div aria-live="polite">{notice ? <p className={`notice notice-${notice.tone}`} role={notice.tone === "error" ? "alert" : "status"}>{notice.text}</p> : null}</div>

      {canWrite ? (
        data.schedulable.length === 0 ? (
          <StateMessage title="No hay piezas listas para programar"
            action={<button type="button" className="btn" onClick={() => onNavigate("studio")}>Abrir el estudio creativo</button>}>
            Hace falta una campaña con contenido aprobado y una pieza aprobada por otra persona.
          </StateMessage>
        ) : (
          <form className="panel form" onSubmit={submit}>
            <h3>Programar una publicación</h3>
            <label>Pieza aprobada
              <select value={chosen} onChange={(e) => setRender(e.target.value)}>
                {data.schedulable.map((p) => (
                  <option key={p.render_id} value={p.render_id}>
                    {p.campaign_name} · {FORMAT[p.format] ?? p.format} · {p.piece_ref} · {p.template}
                  </option>
                ))}
              </select>
            </label>
            <div className="row">
              <label>Canal
                <select value={channel} onChange={(e) => setChannel(e.target.value as "instagram" | "facebook")}>
                  <option value="instagram">Instagram</option>
                  <option value="facebook">Facebook</option>
                </select>
              </label>
              <label>Fecha y hora<input type="datetime-local" value={date} onChange={(e) => setDate(e.target.value)} required /></label>
            </div>
            <button type="submit" className="btn btn-primary" disabled={busy || !chosen}>Programar en DEMO</button>
          </form>
        )
      ) : null}

      {data.items.length === 0 ? (
        <StateMessage title="Todavía no hay publicaciones">Lo que programes aparecerá aquí con su estado e historial.</StateMessage>
      ) : (
        <>
          <div className="toolbar">
            <select aria-label="Filtrar por estado" value={filter} onChange={(e) => setFilter(e.target.value)}>
              <option value="">Todos los estados</option>
              {Object.entries(STATUS).map(([key, [label]]) => <option key={key} value={key}>{label}</option>)}
            </select>
            <span className="muted small" role="status">{shown.length} de {data.items.length}</span>
          </div>
          {days.map((day) => (
            <section key={day} aria-label={day} className="agenda-day">
              <h3>{day}</h3>
              <ul className="list">
                {ordered
                  .filter((i) => new Date(i.scheduled_at).toLocaleDateString("es", { weekday: "long", day: "numeric", month: "long", year: "numeric" }) === day)
                  .map((item) => (
                    <Row key={item.id} item={item} canWrite={canWrite} busy={busy}
                      onCancel={() => void act(() => run((s) => publications.cancel(s, item.id)), "Publicación cancelada.")}
                      onReschedule={(iso) => void act(() => run((s) => publications.reschedule(s, item.id, iso)), "Publicación reprogramada.")} />
                  ))}
              </ul>
            </section>
          ))}
        </>
      )}
    </section>
  );
}
