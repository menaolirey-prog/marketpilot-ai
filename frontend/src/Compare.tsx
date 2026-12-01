// Tres propuestas de composición lado a lado (con la misma foto y sin generar imágenes) y control de
// calidad de la elegida. Comparar no guarda nada.
import { useEffect, useRef, useState } from "react";
import { creative, describeError, type Proposal, type QualityReport, type RenderBody } from "./api";
import { useSession } from "./session";

const FINDING: Record<string, string> = {
  recorte_pierde_sujeto: "El recorte deja fuera buena parte de la zona principal",
  texto_fuera_del_lienzo: "Texto fuera del lienzo", margen_insuficiente: "Margen insuficiente", texto_desbordado: "Texto desbordado",
  texto_pequeno: "Texto pequeño", contraste_bajo: "Contraste bajo", bloques_superpuestos: "Bloques superpuestos", logo_pequeno: "Logotipo pequeño",
  url_incompleta_o_partida: "URL incompleta o partida", foto_ampliada: "Foto ampliada (puede verse borrosa)", foto_principal_repetida: "Foto principal repetida en otra pieza",
  composicion_repetida: "Composición repetida", fondo_consecutivo: "Mismo fondo en láminas seguidas", imagen_mismo_lugar: "Imagen en el mismo lugar en láminas seguidas",
  estilo_dominante: "Un estilo domina",
};

export function Compare({ body, chosen, onChoose }: {
  body: RenderBody;
  chosen: { design: string; mirror: boolean };
  onChoose: (design: string, mirror: boolean) => void;
}) {
  const { run } = useSession();
  const [items, setItems] = useState<(Proposal & { url: string })[]>([]);
  const [report, setReport] = useState<QualityReport | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const urls = useRef<string[]>([]);
  const release = () => { urls.current.forEach((u) => URL.revokeObjectURL(u)); urls.current = []; };
  const base = [body.campaign_id, body.piece_ref, body.format, body.photo_id, (body.extra_photo_ids ?? []).join()].join("|");
  useEffect(() => { release(); setItems([]); setReport(null); setError(""); }, [base]);
  useEffect(() => release, []);
  useEffect(() => { setReport(null); }, [chosen.design, chosen.mirror]);

  async function compare(mirror: boolean) {
    setBusy("compare");
    setError("");
    release();
    setItems([]);
    try {
      const { proposals } = await run((s) => creative.proposals(s, { ...body, design: "", mirror: false }));
      // Una por una: el servidor renderiza una sola vista a la vez.
      for (const p of proposals) {
        const result = await run((s) => creative.previewPiece(s, { ...body, design: p.key, mirror: mirror && p.mirrorable, slide: 1 }));
        const url = URL.createObjectURL(result.blob);
        urls.current.push(url);
        setItems((old) => [...old, { ...p, mirrorable: p.mirrorable, url }]);
      }
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy("");
    }
  }

  async function check() {
    setBusy("check");
    setError("");
    try {
      setReport(await run((s) => creative.checkPiece(s, { ...body, design: chosen.design, mirror: chosen.mirror })));
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy("");
    }
  }

  return (
    <section className="compare" aria-label="Comparar propuestas">
      <div className="row wrap">
        <button type="button" className="btn" disabled={!!busy} onClick={() => void compare(false)}>{busy === "compare" ? "Preparando propuestas…" : "Comparar 3 propuestas"}</button>
        <button type="button" className="btn" disabled={!!busy || !items.length} onClick={() => void compare(true)}>Ver en espejo</button>
        <button type="button" className="btn" disabled={!!busy} onClick={() => void check()}>{busy === "check" ? "Revisando…" : "Control de calidad"}</button>
      </div>
      {error ? <p className="notice notice-error" role="alert">{error}</p> : null}
      {items.length ? (
        <div className="proposal-grid">
          {items.map((p, i) => (
            <figure key={p.key} className={chosen.design === p.key ? "chosen" : ""}>
              <img src={p.url} alt={`Propuesta ${"ABC"[i]}: ${p.name}`} />
              <figcaption className="small">
                <strong>Propuesta {"ABC"[i]} · {p.name}</strong>{p.recommended ? " (recomendada)" : ""}<br />
                <span className="muted">Imagen: {body.photo_id ? p.image : p.without_photo}</span>
              </figcaption>
              <button type="button" className={`btn small ${chosen.design === p.key ? "btn-primary" : ""}`} aria-pressed={chosen.design === p.key}
                onClick={() => onChoose(p.key, false)}>{chosen.design === p.key && !chosen.mirror ? "Elegida" : "Elegir"}</button>
              {p.mirrorable ? <button type="button" className="btn small" onClick={() => onChoose(p.key, true)}>{chosen.design === p.key && chosen.mirror ? "Elegida en espejo" : "Elegir en espejo"}</button> : null}
            </figure>
          ))}
        </div>
      ) : null}
      {chosen.design ? <p className="small" role="status">Composición elegida: <strong>{chosen.design}{chosen.mirror ? " (espejo)" : ""}</strong>. «Generar PNG» la guarda como borrador. <button type="button" className="btn small" onClick={() => onChoose("", false)}>Volver a la recomendada</button></p> : null}
      {report ? (
        <div className="notice notice-info small">
          <p><strong>Comprobaciones automáticas: {report.findings.length ? `${report.findings.length} aviso(s)` : "sin avisos"}.</strong></p>
          {report.findings.length ? <ul className="plain">{report.findings.map((f, i) => <li key={i}>{f.slide ? `Lámina ${f.slide}: ` : ""}{FINDING[f.code] ?? f.code} ({f.detail})</li>)}</ul> : null}
          <p>No revisado automáticamente; revísalo tú antes de aprobar:</p>
          <ul>{report.human_review.map((t) => <li key={t}>{t}</li>)}</ul>
        </div>
      ) : null}
    </section>
  );
}
