import { ContentVersions } from "./ContentVersions";
import { AngleChooser } from "./AngleChooser";
import { ReelHookChooser } from "./ReelHookChooser";
import { ShootSheetView } from "./ShootSheetView";
import { WeeklyPlan } from "./WeeklyPlan";
import { StrategyEditor } from "./StrategyEditor";
import { useCallback, useEffect, useState } from "react";
import {
  campaigns,
  describeError,
  REEL_TEMPLATE_LABEL,
  type Artifact,
  type CampaignDetail,
  type ContentBundle,
  type ContentPiece,
  type EntryLink,
  type Finding,
  type ShootSheet,
  type StrategyPlan,
} from "./api";
import { Loading } from "./components";
import { useSession } from "./session";
import { Details } from "./ui";

const CHANNEL_LABEL: Record<string, string> = {
  email: "Correo",
  instagram: "Instagram",
  facebook: "Facebook",
  linkedin: "LinkedIn",
  whatsapp: "WhatsApp",
  sitio_web: "Sitio web",
  anuncios: "Anuncios",
};
const FORMAT_LABEL: Record<string, string> = { post: "Publicación", anuncio: "Anuncio", correo: "Correo", mensaje: "Mensaje", pagina: "Página", reel: "Reel (guion)", historia: "Historia", seguimiento: "Mensaje de seguimiento" };
const STATUS_LABEL: Record<string, string> = { borrador: "Borrador", aprobado: "Aprobado", reemplazado: "Reemplazado" };
const CATEGORY_LABEL: Record<string, string> = {
  precio: "Precio",
  porcentaje: "Porcentaje",
  descuento: "Descuento",
  promocion: "Promoción",
  gratuidad: "Gratuidad / regalo",
  garantia: "Garantía",
  certificacion: "Certificación",
  urgencia: "Urgencia",
  superlativo: "Superlativo",
  comparativo: "Comparación",
  resultado: "Resultado prometido",
  fecha: "Fecha",
  cifra: "Cifra",
  enlace: "Enlace",
  restriccion: "Restricción de marca",
  fuentes: "Fuentes",
  estructura: "Estructura",
};
const REASON_LABEL: Record<string, string> = {
  revoked: "fuente revocada",
  expired: "fuente vencida",
  superseded: "fuente sustituida",
  unavailable: "fuente no disponible",
  not_yet_valid: "fuente aún no vigente",
};

type Refs = CampaignDetail["kb_refs"];

function sourceLabel(refs: Refs, versionId: string): string {
  const r = refs.find((x) => x.version_id === versionId);
  if (!r) return "fuente ya no disponible";
  const kind = r.kind === "business_profile" ? "Perfil" : r.kind === "service" ? "Servicio" : "Producto";
  return `${kind} «${r.key}» v${r.version_no}`;
}

function Sources({ refs, ids }: { refs: Refs; ids: string[] }) {
  if (ids.length === 0) return null;
  return <span className="muted small"> · Fuente: {ids.map((id) => sourceLabel(refs, id)).join(", ")}</span>;
}

function GenerationInfo({ a }: { a: Artifact }) {
  return (
    <div className="muted small gen-info">
      Versión {a.version_no} · <span className={`badge state-${a.status === "aprobado" ? "vigente" : a.status === "reemplazado" ? "sustituida" : "borrador"}`}>{STATUS_LABEL[a.status]}</span>{" "}
      · {a.source === "human_edit" ? "editada por una persona" : "propuesta por la IA"}{" "}
      {a.kind === "strategy" && a.latest_check ? (
        <span className={`badge ${a.latest_check.result === "PASA" ? "state-vigente" : "state-vencida"}`}>
          {a.latest_check.result === "PASA" ? "Datos comprobados" : "Datos sin respaldo"}
        </span>
      ) : null}
      {a.simulated ? <span className="badge state-demo"> Simulado</span> : null}
      {a.needs_revalidation ? <span className="badge state-vencida"> Requiere revisión ({a.stale_reasons.map((r) => REASON_LABEL[r] ?? r).join(", ")})</span> : null}
      {a.source !== "human_edit" || a.run ? (
        <Details>
          {a.source !== "human_edit" ? <>Modelo: {a.provider ?? "—"} / {a.model ?? "—"}. </> : null}
          {a.run ? <>Consumo: {((a.run.tokens_in ?? 0) + (a.run.tokens_out ?? 0)).toLocaleString("es")} tokens · costo estimado {a.run.cost_estimate ?? "—"} {a.run.currency ?? ""}.</> : null}
        </Details>
      ) : null}
    </div>
  );
}

// ------------------------------------------------------------------ estrategia
function StrategyView({ a, refs, currency }: { a: Artifact; refs: Refs; currency: string | null }) {
  const p = a.body as StrategyPlan;
  const total = p.budget_allocation.reduce((sum, b) => sum + Number(b.amount), 0);
  return (
    <article className="panel" aria-labelledby={`st-${a.id}`}>
      <h3 id={`st-${a.id}`}>Estrategia propuesta</h3>
      <GenerationInfo a={a} />
      <p>{p.summary}</p>
      <div className="grid">
        <section>
          <h4>Hechos verificados</h4>
          <p className="muted small">Solo información aprobada y vigente de la base de conocimiento.</p>
          <ul className="plain">
            {p.verified_facts.map((f, i) => (
              <li key={i}>
                {f.statement}
                <Sources refs={refs} ids={[f.kb_version_id]} />
              </li>
            ))}
            {p.verified_facts.length === 0 ? <li className="muted">Sin hechos registrados.</li> : null}
          </ul>
        </section>
        <section>
          <h4>Hipótesis por validar</h4>
          <ul className="plain">
            {p.hypotheses.map((h, i) => (
              <li key={i}>
                {h.statement} <span className="muted small">— cómo validarla: {h.how_to_validate}</span>
              </li>
            ))}
            {p.hypotheses.length === 0 ? <li className="muted">Sin hipótesis.</li> : null}
          </ul>
        </section>
      </div>
      <h4>Segmentación y posicionamiento</h4>
      <div className="grid">
        {p.segments.map((s) => (
          <section key={s.name} className="subpanel">
            <strong>{s.name}</strong>
            <p>{s.description}</p>
            <p className="muted small">Necesidades: {s.needs.join(" · ")}</p>
          </section>
        ))}
      </div>
      <p>
        <strong>Posicionamiento:</strong> {p.positioning.statement}
      </p>
      <p className="muted small">Diferenciadores: {p.positioning.differentiators.join(" · ")}</p>
      <h4>Mensajes de valor</h4>
      <ul className="plain">
        {p.value_messages.map((m, i) => (
          <li key={i}>
            <strong>{m.segment}:</strong> {m.message}
            <Sources refs={refs} ids={m.kb_version_ids} />
          </li>
        ))}
      </ul>
      <h4>Canales recomendados</h4>
      <ul className="plain">
        {p.channels.map((c) => (
          <li key={c.channel}>
            <strong>{CHANNEL_LABEL[c.channel] ?? c.channel}</strong> — {c.role}. <span className="muted small">{c.rationale}</span>
          </li>
        ))}
      </ul>
      <h4>
        Distribución del presupuesto <span className="badge state-en_revision">Propuesta, no estadística verificada</span>
      </h4>
      {p.budget_allocation.length === 0 ? (
        <p className="muted">El brief no tiene presupuesto: no se propone reparto.</p>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th scope="col">Canal</th>
                <th scope="col">Importe</th>
                <th scope="col">%</th>
                <th scope="col">Razonamiento</th>
              </tr>
            </thead>
            <tbody>
              {p.budget_allocation.map((b) => (
                <tr key={b.channel}>
                  <td>{CHANNEL_LABEL[b.channel] ?? b.channel}</td>
                  <td>
                    {b.amount} {currency ?? ""}
                  </td>
                  <td>{total > 0 ? Math.round((Number(b.amount) / total) * 100) : 0}%</td>
                  <td>{b.rationale}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div className="grid">
        <section>
          <h4>Indicadores (KPI)</h4>
          <ul className="plain">
            {p.kpis.map((k) => (
              <li key={k.name}>
                <strong>{k.name}:</strong> {k.description} <span className="muted small">Medición: {k.measurement}</span>
              </li>
            ))}
          </ul>
        </section>
        <section>
          <h4>Riesgos y supuestos</h4>
          <ul className="plain">
            {p.risks.map((r, i) => (
              <li key={i}>
                {r.risk} <span className="muted small">Mitigación: {r.mitigation}</span>
              </li>
            ))}
            {p.assumptions.map((s, i) => (
              <li key={`a${i}`} className="muted">
                Supuesto: {s}
              </li>
            ))}
          </ul>
        </section>
      </div>
      <h4>Recomendaciones</h4>
      <ul className="plain">
        {p.recommendations.map((r, i) => (
          <li key={i}>{r}</li>
        ))}
      </ul>
      {p.missing_information.length ? (
        <p className="notice notice-info">Información que falta para afinar la estrategia: {p.missing_information.join(" · ")}</p>
      ) : null}
    </article>
  );
}

// ------------------------------------------------------------------ contenido
function FindingsList({ findings }: { findings: Finding[] }) {
  if (findings.length === 0) return null;
  return (
    <ul className="findings" aria-label="Datos sin respaldo">
      {findings.map((f, i) => (
        <li key={i}>
          <span className="badge state-vencida">{CATEGORY_LABEL[f.category] ?? f.category}</span> «{f.excerpt}» — {f.reason}
          {f.field !== "*" ? <span className="muted small"> (campo: {f.field})</span> : null}
        </li>
      ))}
    </ul>
  );
}

const PURPOSE_LABEL: Record<string, string> = { atraer: "Atraer", educar: "Educar", interes: "Generar interés", objeciones: "Responder objeciones", convertir: "Convertir" };
const CONCEPT_LABEL: Record<string, string> = { flujo_conectado: "Flujo conectado", clasificacion: "Clasificación", conversacion: "Conversación", evaluacion: "Evaluación", red_modular: "Red modular" };
const ROLE_LABEL: Record<string, string> = { gancho: "Gancho", problema: "Problema", posibilidades: "Posibilidades", evaluacion: "Evaluación", cta: "Llamada a la acción" };
const NOTE_LABEL: Record<string, string> = {
  titular_repetido: "Titulares casi iguales", frase_repetida: "Frase repetida", titular_largo: "Titular largo", texto_largo: "Texto largo para el canal",
  lamina_larga: "Lámina con demasiado texto", secuencia_incompleta: "Secuencia narrativa incompleta", funcion_repetida: "Dos piezas con la misma función",
  concepto_visual_repetido: "Concepto visual repetido", cta_generico: "Llamada a la acción genérica", texto_denso_en_imagen: "Demasiado texto dentro de la imagen",
};

type Selection = { chosen: Set<string>; toggle: (id: string) => void };

function PieceCard({ piece, findings, refs, link, sheet, selection }: { piece: ContentPiece; findings: Finding[]; refs: Refs; link: EntryLink | null; sheet?: ShootSheet; selection?: Selection }) {
  return (
    <section className={`subpanel piece ${findings.length ? "piece-blocked" : ""}`} aria-label={`${CHANNEL_LABEL[piece.channel] ?? piece.channel} variante ${piece.variant}`}>
      <p className="muted small">
        {FORMAT_LABEL[piece.format] ?? piece.format} · variante {piece.variant} · id {piece.id}{" "}
        {findings.length ? <span className="badge state-vencida">Bloqueada</span> : <span className="badge state-vigente">Sin hallazgos</span>}
      </p>
      {selection ? (
        <label className="small">
          <input type="checkbox" checked={selection.chosen.has(piece.id)} onChange={() => selection.toggle(piece.id)} /> Incluir en la aprobación
        </label>
      ) : null}
      {piece.subject ? (
        <p>
          <strong>Asunto:</strong> {piece.subject}
        </p>
      ) : null}
      {piece.purpose || piece.visual_concept ? (
        <p className="muted small">
          {piece.purpose ? <>Función: <strong>{PURPOSE_LABEL[piece.purpose] ?? piece.purpose}</strong></> : null}
          {piece.visual_concept ? <> · Concepto visual: <strong>{CONCEPT_LABEL[piece.visual_concept] ?? piece.visual_concept}</strong></> : null}
        </p>
      ) : null}
      {piece.headline ? <p className="piece-headline">{piece.headline}</p> : null}
      <p className="piece-body">{piece.body}</p>
      {piece.slides?.length ? (
        <ol className="small" aria-label="Láminas del carrusel">
          {piece.slides.map((s) => (
            <li key={s.role}><span className="muted">{ROLE_LABEL[s.role] ?? s.role}:</span> <strong>{s.headline}</strong> {s.body}</li>
          ))}
        </ol>
      ) : null}
      {piece.script?.length && piece.reel_template ? (
        <p className="muted small">Formato del reel: {REEL_TEMPLATE_LABEL[piece.reel_template] ?? piece.reel_template}</p>
      ) : null}
      {piece.script?.length ? (
        <ol className="small" aria-label="Guion del reel">
          {piece.script.map((b, i) => (
            <li key={i}><span className="muted">{i === 0 ? "Gancho" : i === piece.script!.length - 1 ? "Llamada a la acción" : `Escena ${i + 1}`}:</span> {b.say} <span className="muted">· En pantalla: «{b.on_screen}»</span></li>
          ))}
        </ol>
      ) : null}
      {sheet ? <ShootSheetView sheet={sheet} /> : null}
      <p>
        <strong>Llamada a la acción:</strong> {piece.cta}
      </p>
      {link ? (
        <p className="small">
          <strong>Entrada a la conversación ({link.label}):</strong> <a href={link.url} target="_blank" rel="noopener noreferrer">{link.url}</a>{" "}
          <span className="badge state-vigente">Código {link.code}</span>
        </p>
      ) : (
        <p className="muted small">Sin enlace de entrada: registre un enlace wa.me, ig.me o m.me en el perfil aprobado de la empresa.</p>
      )}
      {piece.hashtags?.length ? <p className="muted">{piece.hashtags.join(" ")}</p> : null}
      {piece.claims.length ? (
        <ul className="plain small">
          {piece.claims.map((c, i) => (
            <li key={i}>
              Afirmación declarada ({c.claim_type}): «{c.text}»
              <Sources refs={refs} ids={[c.kb_version_id]} />
            </li>
          ))}
        </ul>
      ) : null}
      {piece.kb_refs.length ? <p className="muted small">Fuentes de la pieza: {piece.kb_refs.map((id) => sourceLabel(refs, id)).join(", ")}</p> : null}
      <FindingsList findings={findings} />
    </section>
  );
}

const DAY_LABEL: Record<string, string> = { lunes: "Lunes", martes: "Martes", "miércoles": "Miércoles", jueves: "Jueves", viernes: "Viernes", "sábado": "Sábado" };

function CalendarView({ bundle }: { bundle: ContentBundle }) {
  const entries = bundle.calendar ?? [];
  if (entries.length === 0) return null;
  const byId = new Map(bundle.pieces.map((p) => [p.id, p]));
  const weeks = [...new Set(entries.map((e) => e.week))].sort((x, y) => x - y);
  return (
    <section className="subpanel" aria-label="Calendario sugerido">
      <h4>Calendario sugerido ({weeks.length} semanas)</h4>
      <p className="muted small">Semanas y días relativos: usted elige la fecha de inicio. Primero atraer, al final convertir y dar seguimiento.</p>
      {weeks.map((w) => (
        <div key={w}>
          <p><strong>Semana {w}</strong></p>
          <ul className="plain small">
            {entries.filter((e) => e.week === w).map((e) => {
              const p = byId.get(e.piece_id);
              return (
                <li key={e.piece_id}>
                  {DAY_LABEL[e.day] ?? e.day}: {p ? `${CHANNEL_LABEL[p.channel] ?? p.channel} · ${FORMAT_LABEL[p.format] ?? p.format}` : e.piece_id}
                </li>
              );
            })}
          </ul>
        </div>
      ))}
    </section>
  );
}

export function ContentView({ a, refs, selection }: { a: Artifact; refs: Refs; selection?: Selection }) {
  const bundle = a.body as ContentBundle;
  const check = a.latest_check;
  const byPiece = (id: string) => (check?.findings ?? []).filter((f) => f.piece_id === id);
  const general = (check?.findings ?? []).filter((f) => f.piece_id === "*");
  const channels = [...new Set(bundle.pieces.map((p) => p.channel))];
  return (
    <article className="panel" aria-labelledby={`ct-${a.id}`}>
      <h3 id={`ct-${a.id}`}>Contenido por canal</h3>
      <GenerationInfo a={a} />
      {check ? (
        <p className={`notice ${check.result === "PASA" ? "notice-ok" : "notice-error"}`} role={check.result === "PASA" ? "status" : "alert"}>
          Verificación de afirmaciones ({check.verifier_version}, {check.reason === "approval" ? "al aprobar" : "al generar"}, {new Date(check.checked_at).toLocaleString("es")}):{" "}
          {check.result === "PASA" ? "todos los datos comerciales tienen respaldo en la información aprobada." : `${check.findings.length} datos comerciales sin respaldo en la información aprobada.`}
        </p>
      ) : (
        <p className="notice notice-info">Pendiente de verificación.</p>
      )}
      <FindingsList findings={general} />
      {a.editorial_notes?.length ? (
        <div className="notice notice-info">
          <p><strong>Revisión editorial ({a.editorial_notes.length}):</strong> avisos de diversidad y extensión; no aprueban ni bloquean.</p>
          <ul className="plain small">
            {a.editorial_notes.map((n, i) => <li key={i}>{NOTE_LABEL[n.code] ?? n.code} ({n.pieces.join(" y ")}): {n.detail}</li>)}
          </ul>
        </div>
      ) : null}
      <p className="muted small">Nada se publica automáticamente: el contenido aprobado se copia y publica manualmente.</p>
      <CalendarView bundle={bundle} />
      {channels.map((ch) => (
        <section key={ch}>
          <h4>{CHANNEL_LABEL[ch] ?? ch}</h4>
          <div className="grid">
            {bundle.pieces
              .filter((p) => p.channel === ch)
              .map((p) => (
                <PieceCard key={p.id} piece={p} findings={byPiece(p.id)} refs={refs} link={a.entry_links?.[p.id] ?? null} sheet={a.shoot_sheets?.[p.id]} selection={selection} />
              ))}
          </div>
        </section>
      ))}
    </article>
  );
}

// ------------------------------------------------------------------ corrección humana
function EditContent({ campaign, a, onSaved }: { campaign: CampaignDetail; a: Artifact; onSaved: (msg: string) => void }) {
  const { run } = useSession();
  const original = a.body as ContentBundle;
  const blocked = new Set((a.latest_check?.findings ?? []).map((f) => f.piece_id));
  const [pieces, setPieces] = useState<ContentPiece[]>(() => original.pieces.filter((p) => !blocked.has(p.id)));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const update = (id: string, field: "headline" | "subject" | "body" | "cta", value: string) =>
    setPieces((prev) => prev.map((p) => (p.id === id ? { ...p, [field]: value } : p)));

  async function save() {
    setBusy(true);
    setError(null);
    try {
      await run((s) => campaigns.editContent(s, campaign.id, { schema_version: "content_bundle.v1", pieces }, campaign.row_version));
      onSaved("Corrección guardada como nueva versión. Pulsa «Revalidar» para verificarla de nuevo.");
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <article className="panel form" aria-labelledby="edit-title">
      <h3 id="edit-title">Corregir contenido bloqueado</h3>
      <p className="muted">
        Se proponen sin las piezas bloqueadas ({[...blocked].filter((x) => x !== "*").join(", ") || "ninguna"}). Usa solo datos aprobados de la base de conocimiento; la
        corrección se verifica de nuevo y debe aprobarla otra persona.
      </p>
      {error ? (
        <p className="notice notice-error" role="alert">
          {error}
        </p>
      ) : null}
      {pieces.map((p) => (
        <fieldset key={p.id} className="subpanel">
          <legend>
            {CHANNEL_LABEL[p.channel] ?? p.channel} · variante {p.variant}
          </legend>
          {p.channel === "email" ? (
            <label>
              Asunto
              <input value={p.subject ?? ""} maxLength={160} onChange={(e) => update(p.id, "subject", e.target.value)} />
            </label>
          ) : null}
          <label>
            Titular
            <input value={p.headline ?? ""} maxLength={160} onChange={(e) => update(p.id, "headline", e.target.value)} />
          </label>
          <label>
            Texto
            <textarea value={p.body} rows={4} maxLength={3000} onChange={(e) => update(p.id, "body", e.target.value)} />
          </label>
          <label>
            Llamada a la acción
            <input value={p.cta} maxLength={160} onChange={(e) => update(p.id, "cta", e.target.value)} />
          </label>
          <button type="button" className="btn btn-quiet" onClick={() => setPieces((prev) => prev.filter((x) => x.id !== p.id))}>
            Quitar esta pieza
          </button>
        </fieldset>
      ))}
      <div className="row">
        <button type="button" className="btn btn-primary" disabled={busy || pieces.length === 0} onClick={() => void save()}>
          {busy ? "Guardando…" : "Guardar corrección"}
        </button>
      </div>
    </article>
  );
}

// ------------------------------------------------------------------ panel
function ContentWithSelection({ campaign, content, canSelect, onDone }: { campaign: CampaignDetail; content: Artifact; canSelect: boolean; onDone: (msg: string) => void }) {
  const { run } = useSession();
  const all = (content.body as ContentBundle).pieces.map((p) => p.id);
  const [chosen, setChosen] = useState<Set<string>>(() => new Set(all));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const selecting = canSelect && campaign.state === "CONTENIDO_EN_REVISION" && all.length > 1;
  const selection: Selection | undefined = selecting
    ? { chosen, toggle: (id) => setChosen((prev) => { const next = new Set(prev); if (next.has(id)) next.delete(id); else next.add(id); return next; }) }
    : undefined;
  const partial = chosen.size > 0 && chosen.size < all.length;
  async function keepSome() {
    setBusy(true);
    setErr(null);
    try {
      await run((s) => campaigns.selectPieces(s, campaign.id, all.filter((id) => chosen.has(id)), campaign.row_version));
      onDone(`Quedó una versión con ${chosen.size} de ${all.length} piezas. Quien la apruebe debe ser otra persona con rol aprobador, no quien eligió las piezas.`);
    } catch (e) {
      setErr(describeError(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      {selecting ? (
        <div className="notice notice-info">
          <p><strong>Elegir piezas:</strong> marque las piezas que van a revisión ({chosen.size} de {all.length}). El botón de aquí deja una versión solo con las marcadas (el resto queda en la versión anterior); después la aprueba otra persona con rol aprobador. «Aprobar contenido» aprueba el paquete completo.</p>
          <div className="row">
            <button type="button" className="btn" disabled={busy || !partial} onClick={() => void keepSome()}>
              Quedarme con las {chosen.size} seleccionadas
            </button>
            <button type="button" className="btn" disabled={busy} onClick={() => setChosen(new Set(all))}>Marcar todas</button>
          </div>
          {err ? <p className="notice notice-error" role="alert">{err}</p> : null}
        </div>
      ) : null}
      <ContentView a={content} refs={campaign.kb_refs} selection={selection} />
    </>
  );
}

function CampaignProgress({ campaign, strategy, content }: { campaign: CampaignDetail; strategy: Artifact | undefined; content: Artifact | undefined }) {
  const plan = strategy?.body as StrategyPlan | undefined;
  const bundle = content?.body as ContentBundle | undefined;
  const pieces = bundle?.pieces ?? [];
  const links = pieces.filter((p) => content?.entry_links?.[p.id]).length;
  const check = content?.latest_check;
  const s = campaign.state;
  const strategyApproved = ["ESTRATEGIA_APROBADA", "GENERANDO_CONTENIDO", "VALIDANDO_AFIRMACIONES", "CONTENIDO_EN_REVISION", "CONTENIDO_BLOQUEADO", "CONTENIDO_APROBADO"].includes(s);
  const contentApproved = s === "CONTENIDO_APROBADO";
  type Row = { ok: boolean; label: string; detail?: string };
  const rows: Row[] = [
    { ok: s !== "BORRADOR", label: "Brief enviado" },
    { ok: !!plan && (!plan.angles?.length || plan.chosen_angle != null), label: "Ángulo de la campaña elegido", detail: plan?.angles?.length && plan.chosen_angle != null ? plan.angles[plan.chosen_angle]?.name : undefined },
    { ok: strategyApproved, label: "Estrategia aprobada" },
    { ok: pieces.length > 0, label: "Paquete de contenido generado", detail: pieces.length ? `${pieces.length} piezas` : undefined },
    { ok: check?.result === "PASA", label: "Datos comerciales comprobados", detail: check && check.result !== "PASA" ? `${check.findings.length} bloqueadas` : undefined },
    { ok: (bundle?.calendar?.length ?? 0) > 0, label: "Calendario sugerido", detail: bundle?.calendar?.length ? `${Math.max(...bundle.calendar.map((e) => e.week))} semanas` : undefined },
    { ok: pieces.length > 0 && links === pieces.length, label: "Enlace de entrada y código en cada pieza", detail: pieces.length ? `${links} de ${pieces.length}` : undefined },
    { ok: contentApproved, label: "Contenido aprobado" },
  ];
  const waiting: string[] = [];
  if (s === "ESTRATEGIA_EN_REVISION") waiting.push("Espera su aprobación: la estrategia (elija un ángulo y apruebe).");
  if (s === "CONTENIDO_EN_REVISION") waiting.push("Espera su aprobación: el paquete de contenido (todo o pieza por pieza).");
  if (s === "CONTENIDO_BLOQUEADO") waiting.push("Hay piezas detenidas por datos sin respaldo: corríjalas o vuelva a generarlas.");
  const missing = rows.filter((r) => !r.ok);
  if (s === "BORRADOR") return null;
  return (
    <article className="panel" aria-label="Progreso de la campaña">
      <h3>Progreso de la campaña</h3>
      <ul className="plain small">
        {rows.map((r) => (
          <li key={r.label}>
            <span aria-hidden="true">{r.ok ? "✔" : "○"}</span> {r.label}{r.detail ? <span className="muted"> · {r.detail}</span> : null}
            <span className="sr-only">{r.ok ? " (listo)" : " (pendiente)"}</span>
          </li>
        ))}
      </ul>
      {waiting.map((w) => <p key={w} className="notice notice-info">{w}</p>)}
      <p className="muted small">{missing.length === 0 ? "Todo listo." : `Falta: ${missing.map((r) => r.label.toLowerCase()).join(", ")}.`}</p>
    </article>
  );
}

export function ArtifactsPanel({ campaign, onChanged }: { campaign: CampaignDetail; onChanged: () => void }) {
  const { run, tenant } = useSession();
  const canWrite = ["editor", "approver", "admin", "owner"].includes(tenant?.role ?? "viewer");
  const [items, setItems] = useState<Artifact[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [editingStrategy, setEditingStrategy] = useState(false);
  const [showHistory, setShowHistory] = useState(false);

  const load = useCallback(async () => {
    try {
      setItems((await run((s) => campaigns.artifacts(s, campaign.id))).artifacts);
      setError(null);
    } catch (e) {
      setError(describeError(e));
    }
  }, [run, campaign.id]);
  useEffect(() => {
    void load();
  }, [load, campaign.row_version]);

  if (error) return <p className="notice notice-error">{error}</p>;
  if (!items) return <Loading label="Cargando estrategia y contenido…" />;
  const strategy = items.find((a) => a.kind === "strategy" && a.status !== "reemplazado") ?? items.find((a) => a.kind === "strategy");
  const content = items.find((a) => a.kind === "content" && a.active) ?? items.find((a) => a.kind === "content" && a.status !== "reemplazado");
  const versioned = campaign.state === "CONTENIDO_APROBADO";
  const blocked = campaign.state === "CONTENIDO_BLOQUEADO";

  return (
    <>
      {notice ? (
        <p className="notice notice-ok" role="status">
          {notice}
        </p>
      ) : null}
      {strategy && editingStrategy ? (
        <StrategyEditor
          key={strategy.id}
          campaign={campaign}
          a={strategy}
          onCancel={() => setEditingStrategy(false)}
          onSaved={(msg) => {
            setEditingStrategy(false);
            setNotice(msg);
            void load();
            onChanged();
          }}
        />
      ) : strategy ? (
        <>
          {canWrite && campaign.state === "ESTRATEGIA_EN_REVISION" ? (
            <div className="row">
              <button type="button" className="btn" onClick={() => { setNotice(null); setEditingStrategy(true); }}>
                Editar estrategia
              </button>
            </div>
          ) : null}
          <AngleChooser
            key={strategy.id}
            campaign={campaign}
            a={strategy}
            canChoose={canWrite && campaign.state === "ESTRATEGIA_EN_REVISION"}
            onSaved={(msg) => {
              setNotice(msg);
              void load();
              onChanged();
            }}
          />
          <ReelHookChooser
            key={`reel-${strategy.id}`}
            campaign={campaign}
            a={strategy}
            canChoose={canWrite && campaign.state === "ESTRATEGIA_EN_REVISION"}
            onSaved={(msg) => {
              setNotice(msg);
              void load();
              onChanged();
            }}
          />
          <StrategyView a={strategy} refs={campaign.kb_refs} currency={campaign.budget_currency} />
        </>
      ) : (
        <p className="muted">La estrategia se generará al enviar el brief.</p>
      )}
      {versioned ? (
        <ContentVersions campaign={campaign} items={items.filter((a) => a.kind === "content")} onItems={setItems} />
      ) : null}
      <CampaignProgress campaign={campaign} strategy={strategy} content={content} />
      {content && (campaign.channels ?? []).includes("instagram") ? <WeeklyPlan key={campaign.id} campaign={campaign} /> : null}
      {content && !versioned ? (
        <ContentWithSelection key={content.id} campaign={campaign} content={content} canSelect={canWrite} onDone={(msg) => { setNotice(msg); void load(); onChanged(); }} />
      ) : null}
      {content && blocked && canWrite ? (
        editing ? (
          <EditContent
            key={content.id}
            campaign={campaign}
            a={content}
            onSaved={(msg) => {
              setEditing(false);
              setNotice(msg);
              void load();
              onChanged();
            }}
          />
        ) : (
          <div className="row">
            <button type="button" className="btn" onClick={() => setEditing(true)}>
              Corregir contenido
            </button>
          </div>
        )
      ) : null}
      {items.length > 0 ? (
        <article className="panel">
          <h3>
            Versiones{" "}
            <button type="button" className="btn btn-quiet" onClick={() => setShowHistory((v) => !v)} aria-expanded={showHistory}>
              {showHistory ? "Ocultar" : "Mostrar"}
            </button>
          </h3>
          {showHistory ? (
            <ul className="plain">
              {items.map((a) => (
                <li key={a.id}>
                  {a.kind === "strategy" ? "Estrategia" : "Contenido"} v{a.version_no} · {STATUS_LABEL[a.status]} ·{" "}
                  {a.source === "human_edit" ? "editada por una persona" : "propuesta por la IA"} · {new Date(a.created_at).toLocaleString("es")}
                  {a.latest_check ? <span className={`badge ${a.latest_check.result === "PASA" ? "state-vigente" : "state-vencida"}`}> {a.latest_check.result === "PASA" ? "Datos comprobados" : "Datos sin respaldo"}</span> : null}
                  {a.needs_revalidation ? <span className="badge state-vencida"> Revalidar</span> : null}
                </li>
              ))}
            </ul>
          ) : null}
        </article>
      ) : null}
    </>
  );
}
