import type { ArtDirection, PhotoSuggestion } from "./api";
import { Compare } from "./Compare";
import { ReelJobs } from "./ReelJobs";
import { ReelVoice, type ReelAudio } from "./ReelVoice";
import { shortId, VisualLibrary } from "./Library";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  campaigns,
  creative,
  describeError,
  type BrandKit,
  type BrandKitInput,
  type BrandPhoto,
  type Campaign,
  type ContentPiece,
  type CreativePiece,
  type Reel,
} from "./api";
import { Loading } from "./components";
import { AiImages } from "./AiImages";
import { useSession } from "./session";

const FORMATS: [string, string][] = [
  ["post_cuadrado", "Post cuadrado (1080×1080)"],
  ["post_vertical", "Post vertical (1080×1350)"],
  ["anuncio_horizontal", "Anuncio horizontal (1200×628)"],
  ["carrusel", "Carrusel (5 láminas)"],
];
const SHAPES: Record<string, [number, number]> = { post_cuadrado: [56, 56], post_vertical: [52, 65], anuncio_horizontal: [72, 38], carrusel: [56, 56] };
const TEMPLATES: [string, string, string][] = [
  ["direccion", "Dirección de arte (automática)", "mini-editorial"],
  ["campana", "Campaña con imagen", "mini-comercial"],
  ["infografica", "Infográfica corporativa", "mini-infografica"],
  ["editorial", "Editorial premium", "mini-editorial"],
  ["comercial", "Fotográfica comercial", "mini-comercial"],
  ["minimal", "Minimalista corporativa", "mini-minimal"],
];
// Plantillas anteriores: ya no se ofrecen, pero sus piezas siguen en la galería.
const OLD_TEMPLATES: Record<string, string> = { banda: "Editorial clara (anterior)", marco: "Editorial oscura (anterior)" };
const FONTS = ["poppins", "inter", "montserrat", "lora", "playfairdisplay"];
const formatLabel = (key: string) => FORMATS.find(([k]) => k === key)?.[1] ?? key;
const EMPTY_KIT: BrandKitInput = { brand_name: "", background: "#fdfaf3", text_color: "#14213d", accent: "#d9480f", font: "poppins", logo_png_base64: null };

type Session = { token: string; tenantId?: string };

function StatusBadge({ status }: { status: string }) {
  return <span className={`badge ${status === "aprobado" ? "state-vigente" : status === "reemplazado" ? "state-vencida" : "state-borrador"}`}>{status}</span>;
}

function saveFile(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Los archivos exigen autenticación: se descargan con el token y se muestran desde una URL local temporal. */
function usePreview(fetcher: (s: Session) => Promise<Blob>, key: string) {
  const { run } = useSession();
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let alive = true;
    let created: string | null = null;
    setUrl(null);
    setFailed(false);
    run(fetcher)
      .then((blob) => {
        if (!alive) return;
        created = URL.createObjectURL(blob);
        setUrl(created);
      })
      .catch(() => alive && setFailed(true));
    return () => {
      alive = false;
      if (created) URL.revokeObjectURL(created);
    };
    // la clave identifica el archivo; el fetcher se recrea en cada render
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, run]);
  return { url, failed };
}

function PieceImage({ piece }: { piece: CreativePiece }) {
  const { url, failed } = usePreview((s) => creative.pieceFile(s, piece.id), piece.id);
  if (failed) return <p className="muted small">No se pudo cargar la vista previa.</p>;
  if (!url) return <p className="muted small">Cargando vista previa…</p>;
  return <img src={url} width={piece.width} height={piece.height} alt={`${formatLabel(piece.format)}, lámina ${piece.slide_no}`} />;
}

function ReelVideo({ reel }: { reel: Reel }) {
  const { url, failed } = usePreview((s) => creative.reelFile(s, reel.id), reel.id);
  if (failed) return <p className="muted small">No se pudo cargar el video.</p>;
  if (!url) return <p className="muted small">Cargando video…</p>;
  return <video className="reel-preview" src={url} controls preload="auto" playsInline aria-label="Vista previa del reel" />;
}

/** Qué composición eligió el director de arte para la pieza, y las repeticiones que quedan. */
function ArtPlan({ campaignId, pieceRef }: { campaignId: string; pieceRef: string }) {
  const { run } = useSession();
  const [plan, setPlan] = useState<ArtDirection | null>(null);
  useEffect(() => {
    let live = true;
    run((s) => creative.artDirection(s, campaignId)).then((p) => { if (live) setPlan(p); }).catch(() => undefined);
    return () => { live = false; };
  }, [campaignId, run]);
  if (!plan) return null;
  return (
    <div className="notice notice-info small">
      <p><strong>Dirección de arte (contenido v{plan.version_no}):</strong></p>
      <ul className="plain">
        {plan.units.filter((u) => u.piece_ref === pieceRef).map((u) => (
          <li key={`${u.key}-${u.slide}`}>{u.slide ? `Lámina ${u.slide} (${u.role})` : `Intención: ${u.intent}`} → <strong>{u.name}</strong> · imagen: {u.image} · sin foto: {u.without_photo}</li>
        ))}
      </ul>
      <p>{plan.notes.length ? `Repeticiones en la campaña: ${plan.notes.map((n) => `${n.code.replace(/_/g, " ")} (${n.detail})`).join("; ")}` : "Sin repeticiones de composición, fondo consecutivo ni posición de imagen en la campaña."}</p>
    </div>
  );
}

export function StudioView() {
  const { run, tenant, me } = useSession();
  const role = tenant?.role ?? "";
  const canWrite = ["owner", "admin", "editor", "approver"].includes(role);
  const canApprove = ["owner", "approver"].includes(role);
  const mine = (createdBy: string) => createdBy === me?.user_id;

  const [kits, setKits] = useState<BrandKit[] | null>(null);
  const [approved, setApproved] = useState<Campaign[]>([]);
  const [campaignId, setCampaignId] = useState("");
  const [jobsKey, setJobsKey] = useState(0);
  const [content, setContent] = useState<ContentPiece[]>([]);
  const [pieceRef, setPieceRef] = useState("");
  const [format, setFormat] = useState("post_cuadrado");
  const [template, setTemplate] = useState("direccion");
  const [pieces, setPieces] = useState<CreativePiece[]>([]);
  const [photos, setPhotos] = useState<BrandPhoto[]>([]);
  const [photoId, setPhotoId] = useState("");
  const [reused, setReused] = useState<string[]>([]);
  const [design, setDesign] = useState({ design: "", mirror: false });
  const [extras, setExtras] = useState<string[]>([]);
  const [focal, setFocal] = useState<{ x: number; y: number } | null>(null);
  const [audio, setAudio] = useState<ReelAudio>(null);
  const [suggested, setSuggested] = useState<PhotoSuggestion[] | null>(null);
  const [reels, setReels] = useState<Reel[]>([]);
  const [form, setForm] = useState<BrandKitInput>(EMPTY_KIT);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [preview, setPreview] = useState<{ key: string; url: string; slide: number; slides: number } | null>(null);
  const [tab, setTab] = useState<"piezas" | "marca" | "fotos">("piezas");

  const attempt = useCallback(async (label: string, work: () => Promise<void>, done?: string) => {
    setBusy(label);
    setNotice(null);
    try {
      await work();
      if (done) setNotice({ tone: "ok", text: done });
    } catch (e) {
      setNotice({ tone: "error", text: describeError(e) });
    } finally {
      setBusy(null);
    }
  }, []);

  const loadBase = useCallback(async () => {
    setKits(await run((s) => creative.kits(s)));
    setPhotos(await run((s) => creative.photos(s)));
    const all = await run((s) => campaigns.list(s));
    setApproved(all.filter((c) => c.state === "CONTENIDO_APROBADO"));
  }, [run]);

  const loadPieces = useCallback(
    async (id: string) => {
      setPieces(await run((s) => creative.pieces(s, id)));
      setReels(await run((s) => creative.reels(s, id)));
    },
    [run],
  );

  // Al cambiar de empresa se descarta todo el estado de la anterior.
  useEffect(() => {
    setKits(null);
    setCampaignId("");
    setPieces([]);
    setReels([]);
    setPhotos([]);
    setPhotoId("");
    void attempt("load", loadBase);
  }, [tenant?.id, attempt, loadBase]);

  useEffect(() => {
    setContent([]);
    setPieceRef("");
    setPieces([]);
    setReels([]);
    if (!campaignId) return;
    void attempt("load", async () => {
      const response = await run((s) => campaigns.artifacts(s, campaignId));
      const artifact = response.artifacts.find((a) => a.kind === "content" && a.active);
      const list = (artifact?.body as unknown as { pieces?: ContentPiece[] } | undefined)?.pieces ?? [];
      setContent(list);
      setPieceRef(list[0]?.id ?? "");
      await loadPieces(campaignId);
    });
  }, [campaignId, run, attempt, loadPieces]);

  const activeKit = kits?.find((k) => k.status === "aprobado");
  const selected = content.find((p) => p.id === pieceRef);
  const renders = Object.values(
    pieces.reduce<Record<string, CreativePiece[]>>((groups, p) => {
      (groups[p.render_id] ??= []).push(p);
      return groups;
    }, {}),
  ).reverse();

  async function submitKit(event: FormEvent) {
    event.preventDefault();
    await attempt("kit", async () => {
      await run((s) => creative.createKit(s, form));
      setForm(EMPTY_KIT);
      await loadBase();
    }, "Kit creado. Debe aprobarlo otra persona.");
  }

  function readLogo(file: File | undefined) {
    if (!file) return setForm((f) => ({ ...f, logo_png_base64: null }));
    const reader = new FileReader();
    reader.onload = () => setForm((f) => ({ ...f, logo_png_base64: String(reader.result).split(",")[1] ?? null }));
    reader.readAsDataURL(file);
  }

  const directed = template === "direccion";
  const renderBody = {
    campaign_id: campaignId, piece_ref: pieceRef, format, template, photo_id: photoId || null,
    design: directed ? design.design : "", mirror: directed && design.mirror,
    extra_photo_ids: directed && photoId ? extras.filter((id) => id !== photoId) : [],
    focal_x: directed && photoId && focal ? focal.x : null,
    focal_y: directed && photoId && focal ? focal.y : null,
  };
  useEffect(() => { setDesign({ design: "", mirror: false }); setSuggested(null); }, [campaignId, pieceRef, format, template]);
  useEffect(() => { setFocal(null); }, [photoId]);
  const suggest = () =>
    attempt("preview", async () => { setSuggested(await run((s) => creative.suggestPhotos(s, campaignId, pieceRef))); });

  const generate = () =>
    attempt("png", async () => {
      setReused([]);
      const made = await run((s) => creative.render(s, renderBody));
      setReused(made.hero_reused_in ?? []);
      await loadPieces(campaignId);
    }, "Piezas listas.");

  // La vista previa solo vale para la selección con la que se pidió.
  const previewKey = [tenant?.id, campaignId, pieceRef, format, template, photoId, design.design, design.mirror, extras.join(), focal?.x, focal?.y].join("|");
  useEffect(() => () => {
    if (preview) URL.revokeObjectURL(preview.url);
  }, [preview]);
  const showPreview = (slide: number) =>
    attempt("preview", async () => {
      const result = await run((s) => creative.previewPiece(s, { ...renderBody, slide }));
      setPreview({ key: previewKey, url: URL.createObjectURL(result.blob), slide, slides: result.slides });
    });

  const download = (name: string, fetcher: (s: Session) => Promise<Blob>) =>
    attempt("download", async () => saveFile(await run(fetcher), name));

  const reloadPieces = useCallback(async () => { if (campaignId) await loadPieces(campaignId); }, [campaignId, loadPieces]);
  const act = (label: string, work: (s: Session) => Promise<unknown>, done: string) =>
    attempt(label, async () => {
      await run(work);
      await Promise.all([loadBase(), campaignId ? loadPieces(campaignId) : Promise.resolve()]);
    }, done);

  return (
    <section className="studio" aria-labelledby="studio-title">
      <header className="page-head">
        <div>
          <h2 id="studio-title">Estudio creativo</h2>
          <p className="muted">Piezas y reels creados solo con contenido aprobado. Nada se publica automáticamente.</p>
        </div>
      </header>

      <div aria-live="polite">
        {busy === "png" ? <p className="notice notice-info">Generando imágenes…</p> : null}
        {busy === "reel" ? <p className="notice notice-info">Generando el reel. Puede tardar hasta un minuto o más; no cierres esta página.</p> : null}
        {notice ? <p className={`notice notice-${notice.tone}`} role={notice.tone === "error" ? "alert" : "status"}>{notice.text}</p> : null}
      </div>

      <nav className="tabs" aria-label="Estudio">
        {([["piezas", "Diseño y galería"], ["marca", "Kit de marca"], ["fotos", "Fotografías"]] as const).map(([key, label]) => (
          <button key={key} type="button" aria-current={tab === key ? "page" : undefined} onClick={() => setTab(key)}>{label}</button>
        ))}
      </nav>

      {tab === "marca" ? <article className="panel">
        <h3>Kit de marca</h3>
        {kits === null ? <Loading label="Cargando kit de marca…" /> : null}
        {kits?.length === 0 ? <p className="muted">Todavía no hay ningún kit de marca.</p> : null}
        <ul className="list">
          {kits?.filter((k) => k.status !== "reemplazado").map((k) => (
            <li key={k.id}>
              <span className="swatch" style={{ background: k.background }} /> <span className="swatch" style={{ background: k.text_color }} />{" "}
              <span className="swatch" style={{ background: k.accent }} /> <strong>{k.brand_name}</strong> · v{k.version_no} · {k.font}
              {k.has_logo ? " · con logotipo" : ""} <StatusBadge status={k.status} />{" "}
              {k.status === "borrador" && canApprove && !mine(k.created_by) ? (
                <button type="button" className="btn" disabled={!!busy} onClick={() => void act("kit", (s) => creative.approveKit(s, k.id), "Kit aprobado.")}>
                  Aprobar kit
                </button>
              ) : null}
              {k.status === "borrador" && mine(k.created_by) ? <span className="muted small">Pendiente de aprobación por otra persona.</span> : null}
            </li>
          ))}
        </ul>
        {canWrite ? (
          <details>
            <summary>Nueva versión del kit</summary>
            <form className="form" onSubmit={(e) => void submitKit(e)}>
              <div className="studio">
                <div className="controls">
                  <label>Nombre de la marca<input value={form.brand_name} onChange={(e) => setForm({ ...form, brand_name: e.target.value })} required maxLength={60} /></label>
                  <label>Fuente<select value={form.font} onChange={(e) => setForm({ ...form, font: e.target.value })}>{FONTS.map((f) => <option key={f} value={f}>{f}</option>)}</select></label>
                </div>
                <div className="controls">
                  <label>Fondo<input type="color" value={form.background} onChange={(e) => setForm({ ...form, background: e.target.value.toLowerCase() })} /></label>
                  <label>Texto<input type="color" value={form.text_color} onChange={(e) => setForm({ ...form, text_color: e.target.value.toLowerCase() })} /></label>
                  <label>Acento<input type="color" value={form.accent} onChange={(e) => setForm({ ...form, accent: e.target.value.toLowerCase() })} /></label>
                  <label>Logotipo (PNG, opcional)<input type="file" accept="image/png" onChange={(e) => readLogo(e.target.files?.[0])} /></label>
                </div>
              </div>
              <button type="submit" className="btn btn-primary" disabled={!!busy || !form.brand_name.trim()}>Guardar kit</button>
            </form>
          </details>
        ) : null}
      </article> : null}

      {tab === "fotos" ? <VisualLibrary
        photos={photos}
        campaigns={approved}
        canWrite={canWrite}
        canApprove={canApprove}
        mine={mine}
        busy={!!busy}
        onUpload={(body) => attempt("photo", async () => {
          await run((s) => creative.uploadPhoto(s, body));
          setPhotos(await run((s) => creative.photos(s)));
        }, "Fotografía importada; queda pendiente de revisión por otra persona.")}
        onApprove={(id) => void act("photo", (s) => creative.approvePhoto(s, id), "Fotografía aprobada.")}
        onBlock={(id, action, reason) => void act("photo", (s) => creative.blockPhoto(s, id, action, reason), action === "reject" ? "Imagen rechazada." : "Aprobación retirada.")}
      /> : null}

      {tab === "piezas" ? <article className="panel">
        <h3>Nueva pieza a partir de contenido aprobado</h3>
        {approved.length === 0 ? <p className="muted">No hay campañas con contenido aprobado. Apruébalo primero en «Campañas».</p> : null}
        <div className="controls">
          <label>Campaña
            <select value={campaignId} onChange={(e) => setCampaignId(e.target.value)}>
              <option value="">Elige una campaña…</option>
              {approved.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          </label>
          <label>Pieza de texto
            <select value={pieceRef} onChange={(e) => setPieceRef(e.target.value)} disabled={!content.length}>
              {content.map((p) => <option key={p.id} value={p.id}>{p.channel} · variante {p.variant}</option>)}
            </select>
          </label>
          <label>Fotografía
            <select value={photoId} onChange={(e) => setPhotoId(e.target.value)}>
              <option value="">Sin fotografía</option>
              {photos.filter((p) => p.usable).map((p) => <option key={p.id} value={p.id}>{p.title}{p.status === "aprobado" ? "" : " · IA, se revisa con la pieza final"}</option>)}
            </select>
          </label>
        </div>
        {directed && photoId ? (
          <fieldset className="picker">
            <legend>Encuadre de la foto principal</legend>
            <label className="check"><input type="checkbox" checked={!focal} onChange={(e) => setFocal(e.target.checked ? null : { x: 50, y: 50 })} />Automático (zona con más brillo y detalle)</label>
            {focal ? (["x", "y"] as const).map((axis) => (
              <label key={axis}>{axis === "x" ? "Punto focal: izquierda ↔ derecha" : "Punto focal: arriba ↕ abajo"} ({focal[axis]} %)
                <input type="range" min={0} max={100} step={5} value={focal[axis]} onChange={(e) => setFocal({ ...focal, [axis]: Number(e.target.value) })} />
              </label>
            )) : null}
          </fieldset>
        ) : null}
        {directed && photoId ? (
          <fieldset className="picker">
            <legend>Fotos adicionales (cada una ocupa otro hueco; nunca se repiten)</legend>
            {photos.filter((p) => p.usable && p.id !== photoId).map((p) => (
              <label key={p.id} className="check">
                <input type="checkbox" checked={extras.includes(p.id)} disabled={!extras.includes(p.id) && extras.length >= 4}
                  onChange={(e) => setExtras(e.target.checked ? [...extras, p.id] : extras.filter((x) => x !== p.id))} />
                #{shortId(p.id)} {p.title}
              </label>
            ))}
          </fieldset>
        ) : null}
        {campaignId && pieceRef && canWrite ? (
          <div className="small">
            <button type="button" className="btn small" disabled={!!busy} onClick={() => void suggest()}>Sugerir fotografías</button>
            {suggested ? (suggested.length ? (
              <ul className="plain">{suggested.map((x) => (
                <li key={x.id}><button type="button" className="btn small" onClick={() => setPhotoId(x.id)}>Usar #{shortId(x.id)}</button> {photos.find((p) => p.id === x.id)?.title} · coincide en: {x.shared_words.join(", ")}{x.already_used ? " · ya es principal en otra pieza" : ""}</li>
              ))}</ul>
            ) : <p className="muted">Ninguna foto aprobada comparte temas con el texto. Añade temas al importarlas o elige una a mano.</p>) : null}
          </div>
        ) : null}
        <fieldset className="picker">
          <legend>Formato</legend>
          <div className="options">
            {FORMATS.map(([key, label]) => (
              <label key={key} className="option">
                <input type="radio" name="formato" value={key} checked={format === key} onChange={() => setFormat(key)} />
                <span className="shape-box" aria-hidden="true"><span className="shape" style={{ width: SHAPES[key]?.[0], height: SHAPES[key]?.[1] }} /></span>
                <span>{label}</span>
              </label>
            ))}
          </div>
        </fieldset>
        <fieldset className="picker">
          <legend>Plantilla</legend>
          <div className="options">
            {TEMPLATES.map(([key, label, tone]) => (
              <label key={key} className="option">
                <input type="radio" name="plantilla" value={key} checked={template === key} onChange={() => setTemplate(key)} />
                <span className={`mini ${tone}`} aria-hidden="true"><i /><i /><i /><i /></span>
                <span>{label}</span>
              </label>
            ))}
          </div>
        </fieldset>
        {template === "direccion" && campaignId && pieceRef ? <ArtPlan campaignId={campaignId} pieceRef={pieceRef} /> : null}
        {[photoId, ...extras].some((id) => photos.find((p) => p.id === id && p.ai_generated && p.status !== "aprobado")) ? (
          <p className="notice notice-info">Usas una imagen de IA sin revisión individual. Puedes guardar el borrador; quien apruebe la pieza final debe revisarla (deformaciones, letras, pertinencia).</p>
        ) : null}
        {reused.length ? <p className="notice notice-error" role="alert">La imagen principal ya se usa en otra pieza de esta campaña: {reused.join(", ")}. Revisa si hay una razón para repetirla antes de aprobar.</p> : null}
        {!activeKit && kits !== null ? <p className="muted small">Para generar hace falta un kit de marca aprobado.</p> : null}
        {selected ? (
          <p className="muted small">
            <strong>{selected.headline ?? selected.subject ?? ""}</strong> {selected.body} <em>{selected.cta}</em>
          </p>
        ) : null}
        {canWrite && directed && activeKit && pieceRef ? (
          <Compare body={renderBody} chosen={design} onChoose={(d, mirror) => setDesign({ design: d, mirror })} />
        ) : null}
        {canWrite ? (
          <>
            <div className="row wrap">
              <button type="button" className="btn" disabled={!!busy || !activeKit || !pieceRef} onClick={() => void showPreview(1)}>
                {busy === "preview" ? "Preparando vista previa…" : "Vista previa"}
              </button>
              <button type="button" className="btn btn-primary" disabled={!!busy || !activeKit || !pieceRef} onClick={() => void generate()}>
                {busy === "png" ? "Generando…" : "Generar PNG"}
              </button>
            </div>
            {preview && preview.key === previewKey ? (
              <figure className="preview">
                <img src={preview.url} alt={`Vista previa: lámina ${preview.slide} de ${preview.slides}`} />
                <figcaption className="row wrap">
                  <span className="muted small">Vista previa a media resolución; no se guarda.</span>
                  {preview.slides > 1 ? (
                    <>
                      <button type="button" className="btn small" disabled={!!busy || preview.slide <= 1} onClick={() => void showPreview(preview.slide - 1)}>Anterior</button>
                      <span className="small" role="status">Lámina {preview.slide} de {preview.slides}</span>
                      <button type="button" className="btn small" disabled={!!busy || preview.slide >= preview.slides} onClick={() => void showPreview(preview.slide + 1)}>Siguiente</button>
                    </>
                  ) : null}
                </figcaption>
              </figure>
            ) : null}
          </>
        ) : null}
      </article> : null}

      {tab === "piezas" && campaignId && pieceRef ? (
        <AiImages
          key={`${campaignId}|${pieceRef}`}
          campaignId={campaignId}
          pieceRef={pieceRef}
          pieceRefs={content.map((p) => p.id)}
          canWrite={canWrite}
          canApprove={canApprove}
          save={saveFile}
          onPhotos={() => void run((s) => creative.photos(s)).then(setPhotos).catch(() => undefined)}
        />
      ) : null}

      {tab === "piezas" && campaignId ? (
        <article className="panel">
          <h3>Galería de la campaña</h3>
          {renders.length === 0 ? <p className="muted">Todavía no hay piezas para esta campaña.</p> : null}
          {renders.map((group) => {
            const first = group[0]!;
            // Un reel por versión del motor: los anteriores se conservan, el más nuevo se muestra primero.
            const own = reels.filter((r) => r.source_render_id === first.render_id).sort((a, b) => b.engine_version - a.engine_version);
            const upToDate = own.some((r) => r.current_engine);
            return (
              <section key={first.render_id} className="render-group" aria-label={formatLabel(first.format)}>
                <h4>{formatLabel(first.format)} · {first.piece_ref} · {TEMPLATES.find(([k]) => k === first.template)?.[1] ?? OLD_TEMPLATES[first.template] ?? first.template} <StatusBadge status={first.status} /></h4>
                <div className="gallery">
                  {group.map((p) => (
                    <figure key={p.id}>
                      <PieceImage piece={p} />
                      <button type="button" className="btn" disabled={!!busy} onClick={() => void download(`${p.format}-${p.slide_no}.png`, (s) => creative.pieceFile(s, p.id))}>
                        Descargar PNG{group.length > 1 ? ` ${p.slide_no}` : ""}
                      </button>
                    </figure>
                  ))}
                </div>
                <div className="row wrap">
                  {group.length > 1 ? (
                    <button type="button" className="btn" disabled={!!busy} onClick={() => void download(`${first.format}.zip`, (s) => creative.renderZip(s, first.render_id))}>Descargar ZIP</button>
                  ) : null}
                  {first.status === "borrador" && canApprove && !mine(first.created_by) ? (
                    <button type="button" className="btn btn-primary" disabled={!!busy} onClick={() => void act("approve", (s) => creative.approveRender(s, first.render_id), "Piezas aprobadas.")}>Aprobar piezas</button>
                  ) : null}
                  {first.status === "borrador" && mine(first.created_by) ? <span className="muted small">Pendiente de aprobación por otra persona.</span> : null}
                  {first.format === "carrusel" && first.status === "aprobado" && canWrite ? <ReelVoice value={audio} onChange={setAudio} campaignId={campaignId} pieceRef={first.piece_ref} /> : null}
                  {first.format === "carrusel" && first.status === "aprobado" && (!upToDate || audio) && canWrite ? (
                    <button type="button" className="btn btn-primary" disabled={!!busy} onClick={() => void act("reel", async (s) => { const r = await creative.createReel(s, first.render_id, audio); setJobsKey((k) => k + 1); return r; }, "Reel en cola: se genera en segundo plano (uno a la vez). Puedes seguir trabajando.")}>
                      {busy === "reel" ? "Enviando a la cola…" : own.length ? "Generar reel con el motor nuevo" : "Generar reel MP4"}
                    </button>
                  ) : null}
                </div>
                {first.format === "carrusel" && campaignId ? <ReelJobs campaignId={campaignId} refreshKey={jobsKey} onFinished={reloadPieces} /> : null}
                {own.map((reel) => (
                  <div key={reel.id}>
                    <h4>Reel · motor v{reel.engine_version}{reel.current_engine ? "" : " (anterior)"} · {(reel.duration_ms / 1000).toFixed(1)} s · {reel.has_audio ? `con voz ${reel.narration?.voice ?? ""} · ${reel.narration?.speed ?? 1}×${reel.narration?.trimmed ? " · algunos párrafos solo en pantalla" : ""}` : "sin audio"} {reel.discarded_reason ? <strong>DESCARTADO</strong> : <StatusBadge status={reel.status} />}</h4>
                    {reel.discarded_reason ? <p className="notice notice-error">Descartado: {reel.discarded_reason}. Se conserva como historial; no se puede aprobar ni publicar.</p> : null}
                    <ReelVideo reel={reel} />
                    <div className="row wrap">
                      <button type="button" className="btn" disabled={!!busy} onClick={() => void download("reel.mp4", (s) => creative.reelFile(s, reel.id))}>Descargar MP4</button>
                      {!reel.discarded_reason && canWrite ? <button type="button" className="btn" disabled={!!busy} onClick={() => { const reason = window.prompt("¿Por qué se descarta este reel? No se podrá deshacer.")?.trim(); if (reason && reason.length >= 3) void act("discard", (s) => creative.discardReel(s, reel.id, reason), "Reel descartado."); }}>Descartar</button> : null}
                      {reel.status === "borrador" && !reel.discarded_reason && canApprove && !mine(reel.created_by) ? (
                        <button type="button" className="btn btn-primary" disabled={!!busy} onClick={() => void act("approve", (s) => creative.approveReel(s, reel.id), "Reel aprobado.")}>Aprobar reel</button>
                      ) : null}
                      {reel.status === "borrador" && !reel.discarded_reason && mine(reel.created_by) ? <span className="muted small">Pendiente de aprobación por otra persona.</span> : null}
                    </div>
                  </div>
                ))}
              </section>
            );
          })}
        </article>
      ) : null}
    </section>
  );
}
