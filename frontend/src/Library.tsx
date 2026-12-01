// Biblioteca visual: importar con licencia, filtrar, revisar (otra persona), rechazar o retirar.
// Nada se descarga de Internet: la persona trae el archivo y declara de dónde viene.
import { useEffect, useState } from "react";
import { creative, type BrandPhoto, type PhotoBody } from "./api";
import { useSession } from "./session";

const SOURCES: Record<string, string> = { pexels: "Pexels", unsplash: "Unsplash", pixabay: "Pixabay", propia: "Fotografía propia", otra: "Otra fuente" };
const STATUS: Record<string, string> = { borrador: "Pendiente", aprobado: "Aprobada", rechazada: "Rechazada", retirada: "Aprobación retirada" };
export const shortId = (id: string) => id.slice(0, 8);

function Thumb({ photo }: { photo: BrandPhoto }) {
  const { run } = useSession();
  const [url, setUrl] = useState("");
  useEffect(() => {
    let made = "";
    let live = true;
    run((s) => creative.photoFile(s, photo.id)).then((blob) => {
      if (!live) return;
      made = URL.createObjectURL(blob);
      setUrl(made);
    }).catch(() => undefined);
    return () => { live = false; if (made) URL.revokeObjectURL(made); };
  }, [photo.id, run]);
  return url ? <img src={url} width={photo.width} height={photo.height} alt={photo.title} loading="lazy" /> : <p className="muted small">Cargando…</p>;
}

const EMPTY = { source: "pexels", author: "", source_url: "", license_name: "", license_terms: "", topic: "", sector: "", style: "" };

export function VisualLibrary({ photos, campaigns, canWrite, canApprove, mine, busy, onUpload, onApprove, onBlock }: {
  photos: BrandPhoto[];
  campaigns: { id: string; name: string }[];
  canWrite: boolean;
  canApprove: boolean;
  mine: (id: string) => boolean;
  busy: boolean;
  onUpload: (body: PhotoBody) => Promise<void>;
  onApprove: (id: string) => void;
  onBlock: (id: string, action: "reject" | "withdraw", reason: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("");
  const [source, setSource] = useState("");
  const [campaign, setCampaign] = useState("");
  const [form, setForm] = useState({ title: "", campaign_id: "", ...EMPTY });
  const [commercial, setCommercial] = useState(false);
  const [clean, setClean] = useState(false);
  const [rights, setRights] = useState(false);
  const [image, setImage] = useState("");
  const [blocking, setBlocking] = useState<{ id: string; reason: string } | null>(null);

  const needle = query.trim().toLowerCase();
  const shown = photos.filter((p) =>
    (!status || p.status === status) && (!source || (p.source ?? "") === source) && (!campaign || p.campaign_id === campaign) &&
    (!needle || [p.title, p.topic, p.sector, p.style, p.author, p.id].join(" ").toLowerCase().includes(needle)));
  const field = (key: keyof typeof form, label: string, max: number, required = false) => (
    <label>{label}<input value={form[key]} maxLength={max} required={required} onChange={(e) => setForm({ ...form, [key]: e.target.value })} /></label>
  );

  function read(file: File | undefined) {
    if (!file) return setImage("");
    const reader = new FileReader();
    reader.onload = () => setImage(String(reader.result).split(",")[1] ?? "");
    reader.readAsDataURL(file);
  }

  return (
    <article className="panel" aria-labelledby="library-title">
      <h3 id="library-title">Biblioteca visual</h3>
      <div className="controls">
        <label>Buscar (tema, sector, estilo, autor o código)<input value={query} onChange={(e) => setQuery(e.target.value)} /></label>
        <label>Estado<select value={status} onChange={(e) => setStatus(e.target.value)}><option value="">Todos</option>{Object.entries(STATUS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
        <label>Origen<select value={source} onChange={(e) => setSource(e.target.value)}><option value="">Todos</option>{Object.entries(SOURCES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
        <label>Campaña<select value={campaign} onChange={(e) => setCampaign(e.target.value)}><option value="">Todas</option>{campaigns.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label>
      </div>
      <p className="muted small" role="status">{shown.length} de {photos.length} recursos.</p>
      <div className="gallery">
        {shown.map((p) => (
          <figure key={p.id} data-photo={shortId(p.id)}>
            <Thumb photo={p} />
            <figcaption className="small">
              <strong>#{shortId(p.id)}</strong> {p.title} <span className={`badge ${p.status === "aprobado" ? "state-vigente" : p.status === "borrador" ? "" : "state-vencida"}`}>{STATUS[p.status] ?? p.status}</span>
              <br /><span className="muted">{p.width}×{p.height} · usada en {p.used_in ?? 0} diseño(s){p.ai_generated && p.usable && p.status !== "aprobado" ? " · IA: disponible para borradores" : ""}</span>
              <br />
              {p.source ? (
                <span className="muted">{SOURCES[p.source]}{p.author ? ` · ${p.author}` : ""} · {p.license_name}
                  {p.source_url ? <> · <a href={p.source_url} target="_blank" rel="noreferrer noopener">origen</a></> : null}
                  {p.license_terms ? ` · ${p.license_terms}` : ""}</span>
              ) : <span className="muted">{p.provenance} (sin ficha de licencia)</span>}
              <br /><span className="muted">Cargada por {shortId(p.created_by)} el {new Date(p.created_at).toLocaleDateString("es")}
                {p.approved_by && p.approved_at ? ` · aprobada por ${shortId(p.approved_by)} el ${new Date(p.approved_at).toLocaleDateString("es")}` : ""}
                {p.blocked_by && p.blocked_at ? ` · ${STATUS[p.status]?.toLowerCase()} por ${shortId(p.blocked_by)} el ${new Date(p.blocked_at).toLocaleDateString("es")}: ${p.blocked_reason}` : ""}</span>
            </figcaption>
            <div className="row wrap">
              {p.status === "borrador" && canApprove && !mine(p.created_by) ? <button type="button" className="btn small" disabled={busy} onClick={() => onApprove(p.id)}>Aprobar</button> : null}
              {(p.status === "borrador" || p.status === "aprobado") && canApprove ? (
                <button type="button" className="btn small" disabled={busy} onClick={() => setBlocking({ id: p.id, reason: "" })}>{p.status === "borrador" ? "Rechazar" : "Retirar aprobación"}</button>
              ) : null}
            </div>
            {blocking?.id === p.id ? (
              <form className="form" onSubmit={(e) => { e.preventDefault(); onBlock(p.id, p.status === "borrador" ? "reject" : "withdraw", blocking.reason); setBlocking(null); }}>
                <label>Motivo<input value={blocking.reason} minLength={3} maxLength={300} required onChange={(e) => setBlocking({ id: p.id, reason: e.target.value })} /></label>
                <p className="muted small">Es definitivo: la imagen no podrá usarse en piezas nuevas, aprobaciones ni programaciones. El archivo y el historial se conservan.</p>
                <div className="row wrap"><button type="submit" className="btn small btn-primary" disabled={busy}>Confirmar</button><button type="button" className="btn small" onClick={() => setBlocking(null)}>Cancelar</button></div>
              </form>
            ) : null}
          </figure>
        ))}
      </div>
      {canWrite ? (
        <details>
          <summary>Importar fotografía</summary>
          <form className="form" onSubmit={(e) => {
            e.preventDefault();
            if (!rights || !commercial || !clean || !image) return;
            const { title, campaign_id, ...details } = form;
            void onUpload({
              title, rights_confirmed: true, image_base64: image,
              provenance: `${SOURCES[details.source]} · ${details.author || "autor no indicado"} · ${details.license_name}`.slice(0, 500),
              details: { ...details, campaign_id: campaign_id || null, commercial_use: commercial, no_watermark: clean },
            });
          }}>
            {field("title", "Título", 120, true)}
            <label>Origen<select value={form.source} onChange={(e) => setForm({ ...form, source: e.target.value })}>{Object.entries(SOURCES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
            {field("author", "Autor", 160)}
            {field("source_url", "Enlace de la foto en el banco (https)", 500)}
            {field("license_name", "Licencia (nombre, tal como figura en la fuente)", 120, true)}
            {field("license_terms", "Condiciones de uso (atribución, límites…)", 600)}
            {field("topic", "Temas (para buscar y sugerir)", 120)}
            {field("sector", "Sector", 80)}
            {field("style", "Estilo", 80)}
            <label>Campaña (opcional)<select value={form.campaign_id} onChange={(e) => setForm({ ...form, campaign_id: e.target.value })}><option value="">Toda la empresa</option>{campaigns.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label>
            <label>Archivo JPG o PNG (lado menor de 1080 px o más)<input type="file" accept="image/jpeg,image/png" onChange={(e) => read(e.target.files?.[0])} required /></label>
            <label className="check"><input type="checkbox" checked={commercial} onChange={(e) => setCommercial(e.target.checked)} />Leí la licencia y permite el uso comercial de esta foto.</label>
            <label className="check"><input type="checkbox" checked={clean} onChange={(e) => setClean(e.target.checked)} />La revisé: no tiene marcas de agua.</label>
            <label className="check"><input type="checkbox" checked={rights} onChange={(e) => setRights(e.target.checked)} />Confirmo el derecho de uso y el consentimiento o permiso de personas, marcas y lugares reconocibles.</label>
            <button type="submit" className="btn btn-primary" disabled={busy || !rights || !commercial || !clean || !image}>Importar</button>
            <p className="muted small">MarketPilot no verifica la licencia en la fuente: otra persona debe revisarla antes de aprobar.</p>
          </form>
        </details>
      ) : null}
    </article>
  );
}
