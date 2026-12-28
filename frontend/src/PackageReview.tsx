import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, campaigns, creative, describeError, packages, saveBlob, type CampaignPackage, type PackagePiece } from "./api";
import { CHANNEL_LABEL } from "./channels";
import { Loading } from "./components";
import { Icon } from "./icons";
import { ErrorState } from "./Screens";
import { useSession } from "./session";
import { Badge, Details, EmptyState, PageHeader } from "./ui";
import type { View } from "./views";
import { WORKING } from "./Week";

const when = new Intl.DateTimeFormat("es", { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const STEP: Record<string, string> = {
  GENERANDO_ESTRATEGIA: "Pensando la estrategia…",
  GENERANDO_CONTENIDO: "Escribiendo los textos…",
  VALIDANDO_AFIRMACIONES: "Comprobando que cada dato sea cierto…",
};

function fullText(p: PackagePiece): string {
  return [p.subject, p.headline, p.body, p.cta, p.hashtags.map((h) => (h.startsWith("#") ? h : `#${h}`)).join(" ")].filter(Boolean).join("\n\n");
}

/** Un reintento ante fallos pasajeros del dibujo (servidor ocupado o error 5xx). Repetir no duplica nada. */
async function twice<T>(work: () => Promise<T>): Promise<T> {
  try {
    return await work();
  } catch (e) {
    if (!(e instanceof ApiError) || (e.status !== 429 && e.status < 500)) throw e;
    await new Promise((done) => window.setTimeout(done, 1500));
    return work();
  }
}

/** Todas las láminas: quien aprueba tiene que poder ver cada una. */
function PieceArt({ id, piece, first, onRetry }: { id: string; piece: PackagePiece; first: string | null | undefined; onRetry: () => void }) {
  const { run } = useSession();
  const [slide, setSlide] = useState(1);
  const [rest, setRest] = useState<Record<number, string | null>>({});
  const urls = useRef<string[]>([]);
  useEffect(() => () => urls.current.forEach((u) => URL.revokeObjectURL(u)), []);
  useEffect(() => {
    setSlide(1);
    setRest({});
  }, [first]);

  async function show(next: number) {
    setSlide(next);
    if (next === 1 || rest[next]) return;
    setRest((prev) => { const { [next]: _, ...others } = prev; return others; });
    const blob = await twice(() => run((s) => packages.preview(s, id, piece.ref, next))).catch(() => null);
    const url = blob ? URL.createObjectURL(blob) : null;
    if (url) urls.current.push(url);
    setRest((prev) => ({ ...prev, [next]: url }));
  }

  const src = slide === 1 ? first : rest[slide];
  return (
    <>
      <div className="pack-art">
        {src ? <img src={src} alt={`Diseño de la pieza: ${piece.headline ?? piece.cta}${piece.slide_count > 1 ? `, lámina ${slide}` : ""}`} /> : src === null ? <button type="button" className="btn" onClick={() => (slide === 1 ? onRetry() : void show(slide))}>No se pudo mostrar. Reintentar</button> : <span className="muted small">Dibujando…</span>}
      </div>
      {piece.slide_count > 1 ? (
        <div className="pack-slides">
          <button type="button" className="btn" disabled={slide === 1} onClick={() => void show(slide - 1)}>Anterior</button>
          <span className="muted small" role="status">Lámina {slide} de {piece.slide_count}</span>
          <button type="button" className="btn" disabled={slide === piece.slide_count || !first} onClick={() => void show(slide + 1)}>Siguiente</button>
        </div>
      ) : null}
    </>
  );
}

const TEXT_KIND: Record<string, string> = { reel: "Guion de reel: el video se crea en Estudio creativo", correo: "Texto para enviar por correo", mensaje: "Texto para copiar y enviar" };

export function PackageReview({ id, onBack, onNavigate }: { id: string; onBack: () => void; onNavigate: (view: View) => void }) {
  const { run, tenant } = useSession();
  const [pack, setPack] = useState<CampaignPackage | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [out, setOut] = useState<ReadonlySet<string>>(new Set()); // piezas que no se crean ni se programan ahora
  const [art, setArt] = useState<Record<string, string | null>>({}); // null: la vista previa falló
  const [round, setRound] = useState(0); // «Reintentar» vuelve a pedir las vistas previas
  const [busy, setBusy] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);
  const canWrite = (tenant?.role ?? "viewer") !== "viewer";

  const load = useCallback(async () => {
    const next = await run((s) => packages.get(s, id));
    setPack(next);
    return next;
  }, [run, id]);
  useEffect(() => {
    load().catch((e: unknown) => setError(e));
  }, [load]);

  const working = pack !== null && WORKING.has(pack.state);
  const waiting = pack?.state === "FALLIDA" && pack.resume_at !== null;
  useEffect(() => {
    if (!working && !waiting) return;
    const timer = window.setInterval(() => void load().catch(() => undefined), 3000);
    return () => window.clearInterval(timer);
  }, [working, waiting, load]);

  // Vistas previas de una en una: el servidor dibuja cada imagen al momento.
  const urls = useRef<string[]>([]);
  useEffect(() => () => urls.current.forEach((u) => URL.revokeObjectURL(u)), []);
  const wanted = pack && pack.kit_id && canWrite ? `${pack.kit_id}:${pack.state === "CONTENIDO_APROBADO"}:${pack.pieces.filter((p) => p.image_format).map((p) => p.ref).join(",")}` : "";
  const version = pack?.pieces.map((p) => p.body.length + (p.headline ?? "").length).join(",") ?? "";
  useEffect(() => {
    const refs = wanted.split(":")[2]?.split(",").filter(Boolean) ?? [];
    let live = true;
    setArt({});
    void (async () => {
      for (const ref of refs) {
        const blob = await twice(() => run((s) => packages.preview(s, id, ref))).catch(() => null);
        if (!live) return;
        const url = blob ? URL.createObjectURL(blob) : null;
        if (url) urls.current.push(url);
        setArt((prev) => ({ ...prev, [ref]: url }));
      }
    })();
    return () => {
      live = false;
    };
  }, [run, id, wanted, version, round]);

  if (error) return <ErrorState error={error} />;
  if (!pack) return <Loading label="Abriendo la campaña…" />;

  async function act(label: string, work: () => Promise<string | null>) {
    setBusy(label);
    setNotice(null);
    try {
      const done = await work();
      await load();
      if (done) setNotice({ tone: "ok", text: done });
    } catch (e) {
      // Una generación larga puede superar la espera del navegador: si sigue en marcha, no es un error.
      const now = await load().catch(() => null);
      if (!now || !WORKING.has(now.state)) setNotice({ tone: "error", text: describeError(e) });
    } finally {
      setBusy(null);
    }
  }

  /** Genera, aprueba y programa cada imagen. Si una falla, las demás siguen y se puede reintentar. */
  async function produceAll(current: CampaignPackage, skip: ReadonlySet<string>): Promise<string> {
    const todo = current.pieces.filter((p) => p.image_format && !skip.has(p.ref) && !(p.produced && (p.publication || !p.schedulable)));
    if (!current.kit_id || todo.length === 0) return "Campaña aprobada.";
    const kit = current.kit_id;
    const failed: string[] = [];
    for (const [i, p] of todo.entries()) {
      setBusy(`Creando imagen ${i + 1} de ${todo.length}…`);
      try {
        await twice(() => run((s) => packages.produce(s, id, p.ref, kit, p.suggested_at)));
      } catch (e) {
        failed.push(describeError(e));
      }
    }
    if (failed.length) throw new Error(`${failed.length} de ${todo.length} imágenes no se pudieron crear. ${failed[0]}`);
    return "Listo: campaña aprobada. Las piezas con imagen ya están en el calendario.";
  }

  async function finish(work: () => Promise<string>) {
    setBusy("Aprobando…");
    setNotice(null);
    try {
      setNotice({ tone: "ok", text: await work() });
    } catch (e) {
      const own = e instanceof Error && !(e instanceof ApiError) ? e.message : describeError(e);
      setNotice({ tone: "error", text: own });
    } finally {
      await load().catch(() => undefined);
      setBusy(null);
    }
  }

  const approve = () =>
    finish(async () => {
      await run((s) => campaigns.command(s, id, "APPROVE_CONTENT", pack.row_version));
      return produceAll(await load(), out);
    });

  const review = pack.state === "CONTENIDO_EN_REVISION";
  const approved = pack.state === "CONTENIDO_APROBADO";
  const dated = pack.kit_id ? pack.pieces.filter((p) => p.schedulable && !out.has(p.ref)).length : 0;
  const plain = pack.pieces.filter((p) => !p.image_format).length;
  const pendingImages = approved ? pack.pieces.filter((p) => p.image_format && !(p.produced && (p.publication || !p.schedulable))).length : 0;
  const angle = pack.strategy?.angles?.[pack.strategy.chosen_angle ?? 0];

  return (
    <section aria-labelledby="pack-title">
      <button type="button" className="btn btn-quiet" onClick={onBack}><Icon name="back" /> Volver a tu semana</button>
      <PageHeader
        id="pack-title"
        title={pack.name}
        description={working ? "Puedes salir de esta pantalla: seguirá preparándose." : review ? `${pack.pieces.length} piezas listas para revisar.` : approved ? "Campaña aprobada." : undefined}
      />
      {notice ? <p className={`notice notice-${notice.tone}`} role={notice.tone === "error" ? "alert" : "status"}>{notice.text}</p> : null}
      {pack.simulated ? <p className="notice notice-info">Textos de demostración creados con la IA simulada.</p> : null}
      {pack.needs_revalidation && !approved ? <p className="notice notice-error" role="alert">La información de la empresa cambió desde que se escribió. Pide cambios para que se escriba de nuevo.</p> : null}

      {working ? <EmptyState title={STEP[pack.state] ?? "Preparando…"}>Suele tardar entre unos segundos y un par de minutos.</EmptyState> : null}
      {waiting && pack.resume_at ? (
        <EmptyState title="En pausa por el límite del plan gratuito de IA">Seguirá sola el {when.format(new Date(pack.resume_at))}. No tienes que hacer nada.</EmptyState>
      ) : null}
      {pack.state === "FALLIDA" && !waiting ? (
        <EmptyState
          title="No se pudo preparar"
          tone="danger"
          action={canWrite ? <button type="button" className="btn btn-primary" disabled={busy !== null} onClick={() => void act("Reintentando…", async () => { await run((s) => campaigns.command(s, id, "RETRY", pack.row_version)); return null; })}>{busy ?? "Intentar de nuevo"}</button> : undefined}
        >
          La IA no devolvió un resultado válido{pack.last_error_code ? ` (${pack.last_error_code})` : ""}. No se guardó nada incorrecto.
        </EmptyState>
      ) : null}
      {pack.state === "CONTENIDO_BLOQUEADO" ? (
        <EmptyState
          title="Algunos textos tienen datos que no podemos comprobar"
          tone="warning"
          action={canWrite ? (
            <div className="row">
              <button type="button" className="btn btn-primary" disabled={busy !== null} onClick={() => void act("Escribiendo…", async () => { await run((s) => campaigns.command(s, id, "REGENERATE_CONTENT", pack.row_version)); return null; })}>{busy ?? "Escribir de nuevo"}</button>
              <button type="button" className="btn" onClick={() => onNavigate("campaigns")}>Corregir a mano</button>
            </div>
          ) : undefined}
        >
          Se intentó corregir una vez de forma automática. No se puede aprobar hasta que todo esté respaldado por tu información.
        </EmptyState>
      ) : null}
      {["ESTRATEGIA_EN_REVISION", "ESTRATEGIA_APROBADA", "BORRADOR"].includes(pack.state) ? (
        <EmptyState title="Esta campaña sigue paso a paso" action={<button type="button" className="btn" onClick={() => onNavigate("campaigns")}>Abrir en Campañas</button>}>
          La preparación automática se detuvo y ahora necesita una decisión en la pantalla de campañas.
        </EmptyState>
      ) : null}

      {(review || approved) && !pack.kit_id ? (
        <p className="notice notice-info">Falta un kit de marca aprobado, así que todavía no hay imágenes. <button type="button" className="link" onClick={() => onNavigate("studio")}>Crear kit de marca</button></p>
      ) : null}
      {(review || approved) && pack.strategy ? (
        <Details summary="Ver la estrategia">
          <dl className="facts">
            <dt>Resumen</dt>
            <dd>{pack.strategy.summary}</dd>
            {angle ? <><dt>Idea central</dt><dd><strong>{angle.name}.</strong> {angle.idea}</dd></> : null}
            <dt>Para quién</dt>
            <dd>{pack.strategy.segments.map((x) => x.name).join(", ")}</dd>
          </dl>
        </Details>
      ) : null}

      {review || approved ? (
        <div className="pack">
          {pack.pieces.map((p) => (
            <article key={p.ref} className={`pack-card${review && out.has(p.ref) ? " is-out" : ""}`}>
              <div className="pack-top">
                <strong>{CHANNEL_LABEL[p.channel] ?? p.channel}</strong>
                {review && pack.can_approve && pack.kit_id && p.image_format ? (
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={!out.has(p.ref)}
                      disabled={busy !== null}
                      onChange={() => setOut((prev) => { const next = new Set(prev); if (!next.delete(p.ref)) next.add(p.ref); return next; })}
                    />
                    {p.schedulable ? "Programar" : "Crear imagen"}
                  </label>
                ) : p.publication ? (
                  <Badge tone="ok">{p.publication.mode === "REAL" ? "Programada" : "Programada (simulada)"}</Badge>
                ) : null}
              </div>
              {p.image_format && pack.kit_id ? (
                <PieceArt id={id} piece={p} first={art[p.ref]} onRetry={() => setRound((n) => n + 1)} />
              ) : null}
              {p.schedulable ? <span className="muted small">{when.format(new Date(p.publication?.scheduled_at ?? p.suggested_at))}</span> : p.image_format ? null : <span className="muted small">{TEXT_KIND[p.format] ?? "Solo texto, para copiar"}</span>}
              {p.subject ? <p><strong>Asunto:</strong> {p.subject}</p> : null}
              {p.headline ? <h3>{p.headline}</h3> : null}
              <p>{p.body}</p>
              <p><strong>{p.cta}</strong></p>
              {p.hashtags.length ? <p className="muted small">{p.hashtags.map((h) => (h.startsWith("#") ? h : `#${h}`)).join(" ")}</p> : null}
              {approved ? (
                <div className="row">
                  <button type="button" className="btn" onClick={() => void navigator.clipboard.writeText(fullText(p)).then(() => setNotice({ tone: "ok", text: "Texto copiado." }), () => setNotice({ tone: "error", text: "El navegador no permitió copiar." }))}>Copiar texto</button>
                  {p.render_id && p.produced ? (
                    <button type="button" className="btn" disabled={busy !== null} onClick={() => void act("Descargando…", async () => { saveBlob(await run((s) => creative.renderZip(s, p.render_id ?? "")), `${p.ref}.zip`); return null; })}>Descargar imagen</button>
                  ) : null}
                </div>
              ) : null}
            </article>
          ))}
        </div>
      ) : null}

      {review && feedback !== null ? (
        <form
          className="panel form"
          onSubmit={(e) => {
            e.preventDefault();
            const text = feedback.trim();
            void act("Escribiendo de nuevo…", async () => { await run((s) => campaigns.command(s, id, "REQUEST_CONTENT_CHANGES", pack.row_version, text)); setFeedback(null); return null; });
          }}
        >
          <label>¿Qué cambiarías?<textarea rows={3} maxLength={2000} required value={feedback} onChange={(e) => setFeedback(e.target.value)} placeholder="Ej.: textos más cortos y cercanos" /></label>
          <div className="row">
            <button type="submit" className="btn btn-primary" disabled={busy !== null || !feedback.trim()}>{busy ?? "Escribir de nuevo"}</button>
            <button type="button" className="btn" onClick={() => setFeedback(null)}>Cancelar</button>
          </div>
        </form>
      ) : null}

      {review && canWrite && feedback === null ? (
        <div className="pack-bar">
          <p role="status">
            {busy ?? (pack.can_approve
              ? `${dated ? `${dated} con imagen ${dated === 1 ? "irá" : "irán"} al calendario simulado (todavía no se publica en tus redes). ` : ""}${plain ? `${plain} ${plain === 1 ? "texto queda listo" : "textos quedan listos"} para copiar.` : ""}`
              : "Otra persona del equipo debe aprobarla: quien la pide no puede aprobar la suya.")}
          </p>
          <div className="row">
            <button type="button" className="btn" disabled={busy !== null} onClick={() => setFeedback("")}>Pedir cambios</button>
            {pack.can_approve ? <button type="button" className="btn btn-primary" disabled={busy !== null || pack.needs_revalidation} onClick={() => void approve()}>Aprobar todo</button> : null}
          </div>
        </div>
      ) : null}
      {approved && pendingImages > 0 && pack.kit_id && (pack.can_produce || busy) ? (
        <div className="pack-bar">
          <p role="status">{busy ?? `${pendingImages} ${pendingImages === 1 ? "pieza no tiene" : "piezas no tienen"} imagen o fecha todavía.`}</p>
          <button type="button" className="btn btn-primary" disabled={busy !== null} onClick={() => void finish(() => produceAll(pack, new Set()))}>Crear y programar</button>
        </div>
      ) : null}
    </section>
  );
}
