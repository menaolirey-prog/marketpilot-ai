// Tendencias: fuentes públicas reales, evidencias con fecha y oportunidades que una persona convierte en borrador.
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { describeError, trends, type Opportunity, type TrendFeed } from "./api";
import { Loading } from "./components";
import { useSession } from "./session";
import type { View } from "./views";
import { PageHeader } from "./ui";

const day = (iso: string) => new Date(iso).toLocaleDateString("es", { dateStyle: "medium" });

export function TrendsView({ onNavigate }: { onNavigate: (v: View) => void }) {
  const { run, tenant } = useSession();
  const [feeds, setFeeds] = useState<TrendFeed[] | null>(null);
  const [found, setFound] = useState<Opportunity[]>([]);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const canWrite = tenant?.role !== "viewer";

  const load = useCallback(async () => {
    setFeeds(await run((s) => trends.feeds(s)));
    setFound(await run((s) => trends.opportunities(s)));
  }, [run]);
  useEffect(() => { void load().catch((e: unknown) => setError(describeError(e))); }, [load, tenant?.id]);

  async function act(name: string, work: () => Promise<string>) {
    setBusy(name);
    setError("");
    setNote("");
    try {
      setNote(await work());
      await load();
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy("");
    }
  }

  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    void act("add", async () => {
      await run((s) => trends.addFeed(s, String(data.get("title")), String(data.get("url")), Number(data.get("hours"))));
      form.reset();
      return "Fuente añadida.";
    });
  }

  async function refresh() {
    const r = await run((s) => trends.refresh(s));
    if (r.checked === 0) return "Ninguna fuente necesita consultarse todavía según su frecuencia.";
    return r.results.map((x) => `${x.feed}: ${x.status === "ok" ? `${x.new_items} nuevas` : `error (${x.status})`}`).join(" · ");
  }

  if (!feeds) return error ? <p className="notice notice-error" role="alert">{error}</p> : <Loading />;
  return (
    <>
      <PageHeader
        title="Tendencias"
        description="Lectura real de fuentes públicas. Los hechos son las noticias; la lectura comercial es una hipótesis que decides tú. Se miden dos cosas por separado: la relevancia sale solo de la información autorizada de la empresa (qué ofrece), y la corroboración cuenta cuántos sitios distintos hablan del tema. Que muchos sitios lo mencionen no lo vuelve relevante. El orden sigue la relevancia."
        actions={<>
          {canWrite ? (
            <button type="button" className="btn btn-primary" disabled={!!busy || feeds.length === 0} onClick={() => void act("refresh", refresh)}>
              {busy === "refresh" ? "Consultando…" : "Investigar ahora"}
            </button>
          ) : null}
        </>}
      />
      {error ? <p className="notice notice-error" role="alert">{error}</p> : null}
      {note ? <p className="notice notice-info" role="status">{note}</p> : null}
      {found.length === 0 ? <p className="muted">Todavía no hay oportunidades relacionadas con la información autorizada de la empresa.</p> : null}
      {found.map((o) => (
        <article key={o.key} className="panel">
          <h3>{o.topic}</h3>
          <dl className="trend-axes">
            <div><dt>Relevancia para la empresa</dt><dd><strong>{o.relevance}</strong> ({o.relevance_detail.score} pts)</dd></div>
            <div><dt>Corroboración pública</dt><dd><strong>{o.confidence}</strong> · {o.items} noticias de {o.domains.length} sitios en 45 días</dd></div>
          </dl>
          <ul className="small muted">{o.relevance_detail.points.map((p) => <li key={p.reason}>+{p.points} · {p.reason}</li>)}</ul>
          <p>{o.justification}</p>
          <p><strong>Gancho propuesto:</strong> {o.hook}</p>
          <p className="muted">Formatos: {o.formats.join(", ")} · Canales: {o.channels.join(", ")}</p>
          <ul>
            {o.evidence.map((e) => (
              <li key={e.url}>
                <a href={e.url} target="_blank" rel="noreferrer noopener">{e.title}</a>{" "}
                <span className="muted small">{e.source} · publicada {day(e.published_at)} · consultada {day(e.fetched_at)}</span>
              </li>
            ))}
          </ul>
          {canWrite ? (
            <button
              type="button" className="btn" disabled={!!busy}
              onClick={() => void act(o.key, async () => {
                const r = await run((s) => trends.draft(s, o.key));
                return r.replayed ? "Esa oportunidad ya tiene un borrador de esta semana en Campañas." : "Borrador de campaña creado. No se aprobó ni publicó nada.";
              })}
            >
              Crear borrador de campaña
            </button>
          ) : null}
        </article>
      ))}
      <section className="panel">
        <h3>Fuentes ({feeds.length})</h3>
        <ul>
          {feeds.map((f) => (
            <li key={f.id}>
              <strong>{f.title}</strong>{" "}
              <span className="muted small">
                {f.url} · cada {f.every_hours} h · {f.items} noticias · {f.last_at ? `última consulta ${day(f.last_at)}: ${f.last_status === "ok" ? "correcta" : f.last_status}` : "sin consultar"}
              </span>{" "}
              {canWrite ? (
                <button
                  type="button" className="btn small" disabled={!!busy}
                  onClick={() => void act("feed", async () => {
                    await run((s) => trends.updateFeed(s, f.id, !f.active, f.every_hours));
                    return f.active ? "Fuente en pausa." : "Fuente reanudada.";
                  })}
                >
                  {f.active ? "Pausar" : "Reanudar"}
                </button>
              ) : null}
            </li>
          ))}
        </ul>
        {canWrite ? (
          <form onSubmit={add} className="row wrap">
            <label>Nombre<input name="title" required minLength={2} maxLength={120} /></label>
            <label>Dirección RSS o Atom (https)<input name="url" type="url" required maxLength={500} /></label>
            <label>Cada (horas)<input name="hours" type="number" min={1} max={168} defaultValue={24} required /></label>
            <button type="submit" className="btn" disabled={!!busy}>Añadir fuente</button>
          </form>
        ) : null}
        <p className="muted small">La consulta se inicia con «Investigar ahora» y respeta la frecuencia de cada fuente.</p>
        <button type="button" className="btn small" onClick={() => onNavigate("campaigns")}>Ver campañas</button>
      </section>
    </>
  );
}
