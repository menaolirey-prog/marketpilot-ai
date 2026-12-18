// Propuestas visuales con IA: dos estilos para comparar. Cada imagen queda como fotografía en borrador.
import { useCallback, useEffect, useState } from "react";
import { creative, describeError, type AiImages as Data } from "./api";
import { useSession } from "./session";
import { MediaGrid } from "./ui";

const VARIANT: Record<string, string> = { a: "Propuesta A · fotografía editorial", b: "Propuesta B · ilustración 3D" };

function Thumb({ photoId, alt, onDownload }: { photoId: string; alt: string; onDownload: (blob: Blob) => void }) {
  const { run } = useSession();
  const [blob, setBlob] = useState<Blob | null>(null);
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    let created: string | null = null;
    run((s) => creative.photoFile(s, photoId))
      .then((b) => {
        if (!alive) return;
        created = URL.createObjectURL(b);
        setBlob(b);
        setUrl(created);
      })
      .catch(() => alive && setUrl(null));
    return () => {
      alive = false;
      if (created) URL.revokeObjectURL(created);
    };
  }, [photoId, run]);
  if (!url || !blob) return <p className="muted small">Cargando imagen…</p>;
  return (
    <>
      <img src={url} alt={alt} />
      <button type="button" className="btn small" onClick={() => onDownload(blob)}>Descargar imagen</button>
    </>
  );
}

export function AiImages({ campaignId, pieceRef, pieceRefs, canWrite, canApprove, onPhotos, save }: {
  campaignId: string; pieceRef: string; pieceRefs: string[]; canWrite: boolean; canApprove: boolean;
  onPhotos: () => void; save: (blob: Blob, name: string) => void;
}) {
  const { run, me, tenant } = useSession();
  const [data, setData] = useState<Data | null>(null);
  const [rights, setRights] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const canCheck = tenant?.role === "owner" || tenant?.role === "admin";

  const load = useCallback(() => run((s) => creative.aiImages(s)).then(setData).catch((e: unknown) => setNotice({ tone: "error", text: describeError(e) })), [run]);
  useEffect(() => {
    void load();
  }, [load]);

  async function act(key: string, task: () => Promise<unknown>, done: string) {
    setBusy(key);
    setNotice(null);
    try {
      await task();
      setNotice({ tone: "ok", text: done });
    } catch (e) {
      setNotice({ tone: "error", text: describeError(e) });
    } finally {
      await load();
      onPhotos();
      setBusy(null);
    }
  }

  /** Un lote es de 2 o 3 imágenes distintas: el servidor lo corta en el primer fallo, sin reintentos. */
  async function batch(items: { piece_ref: string; variant: "a" | "b" }[]) {
    setBusy("lote");
    setNotice(null);
    try {
      const { results } = await run((s) => creative.imageBatch(s, { campaign_id: campaignId, items, rights_confirmed: true }));
      const ok = results.filter((r) => r.status === "borrador").length;
      const failed = results.find((r) => r.status === "error");
      setNotice({ tone: failed ? "error" : "ok", text: `${ok} de ${results.length} imágenes quedaron como borrador.${failed ? ` Se detuvo en ${failed.piece_ref}: ${failed.error}. No se reintentó.` : ""}` });
    } catch (e) {
      setNotice({ tone: "error", text: describeError(e) });
    } finally {
      await load();
      onPhotos();
      setBusy(null);
    }
  }

  if (!data) return null;
  const mine = data.generations.filter((g) => g.campaign_id === campaignId && g.piece_ref === pieceRef);
  return (
    <article className="panel">
      <h3>Imágenes con IA</h3>
      <p className="muted small">
        Cloudflare Workers AI ({data.model}). Solo imagen: sin texto ni logotipos; los añade la plantilla. Se envía una descripción
        visual genérica, no tus textos. Usadas hoy: {data.used_today} de {data.daily_limit}.
      </p>
      {data.problem ? (
        <p className="notice notice-info" role="status">
          {data.problem === "images_not_configured"
            ? "Cloudflare todavía no está configurado en el servidor. Las credenciales se guardan solo allí."
            : "Falta confirmar en el servidor que la cuenta usa el plan gratuito."}
        </p>
      ) : null}
      {notice ? <p className={`notice notice-${notice.tone}`} role={notice.tone === "error" ? "alert" : "status"}>{notice.text}</p> : null}
      {canWrite ? (
        <>
          <label className="check">
            <input type="checkbox" checked={rights} onChange={(e) => setRights(e.target.checked)} />
            Revisaré cada imagen y confirmo que la empresa acepta usar imágenes generadas con IA.
          </label>
          <div className="row wrap">
            <button type="button" className="btn small" disabled={!!busy || !rights || !!data.problem || !pieceRef}
              onClick={() => void batch([{ piece_ref: pieceRef, variant: "a" }, { piece_ref: pieceRef, variant: "b" }])}>Lote de 2: propuestas A y B de esta pieza</button>
            {pieceRefs.length >= 3 ? (
              <button type="button" className="btn small" disabled={!!busy || !rights || !!data.problem}
                onClick={() => void batch(pieceRefs.slice(0, 3).map((ref, i) => ({ piece_ref: ref, variant: i % 2 ? "b" as const : "a" as const })))}>Lote de 3: una por pieza</button>
            ) : null}
          </div>
          <div className="row wrap">
            {(["a", "b"] as const).map((v) => (
              <button key={v} type="button" className="btn" disabled={!!busy || !rights || !!data.problem || !pieceRef}
                onClick={() => void act(v, () => run((s) => creative.generateImage(s, { campaign_id: campaignId, piece_ref: pieceRef, variant: v, rights_confirmed: true })), "Imagen generada como borrador.")}>
                {busy === v ? "Generando…" : `Generar ${VARIANT[v]}`}
              </button>
            ))}
            {canCheck && !data.problem ? (
              <button type="button" className="btn btn-quiet" disabled={!!busy}
                onClick={() => void act("check", () => run((s) => creative.checkImages(s)), "Credenciales verificadas sin generar imágenes.")}>
                Verificar credenciales
              </button>
            ) : null}
          </div>
        </>
      ) : null}
      {mine.length ? (
        <MediaGrid size="lg" label="Imágenes generadas">
          {mine.map((g) => (
            <figure key={g.id}>
              {g.photo_id ? <Thumb photoId={g.photo_id} alt={VARIANT[g.variant] ?? g.variant} onDownload={(b) => save(b, `ia-${g.variant}-${g.id.slice(0, 8)}.jpg`)} /> : null}
              <figcaption className="small">
                {VARIANT[g.variant]} · {g.status === "ok" ? g.photo_status : g.status === "error" ? `error: ${g.error_code}` : "en curso"}
              </figcaption>
              {g.photo_id && g.photo_status === "borrador" && canApprove && g.created_by !== me?.user_id ? (
                <button type="button" className="btn small" disabled={!!busy}
                  onClick={() => void act(g.id, () => run((s) => creative.approvePhoto(s, g.photo_id!)), "Imagen aprobada. Ya puedes elegirla como fotografía de la pieza.")}>
                  Aprobar imagen
                </button>
              ) : null}
            </figure>
          ))}
        </MediaGrid>
      ) : <p className="muted small">Todavía no hay imágenes para esta pieza.</p>}
    </article>
  );
}
