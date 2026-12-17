import { useEffect, useState } from "react";
import type { ShootSheet, ShootTake } from "./api";

export type PromptTake = ShootTake & { label?: string };

const ROLE_LABEL: Record<string, string> = { gancho: "Gancho", desarrollo: "Desarrollo", cierre: "Llamada a la acción" };

/** Fase 16a/16b: hoja de rodaje del reel (se deriva del guion vigente) y teleprompter para el celular. */
export function ShootSheetView({ sheet }: { sheet: ShootSheet }) {
  const [prompting, setPrompting] = useState(false);
  return (
    <details className="small">
      <summary><strong>Hoja de rodaje</strong> · {sheet.takes.length} tomas · unos {sheet.total_seconds} s{sheet.best_day ? ` · publicar: ${sheet.best_day}` : ""}</summary>
      <p className="muted">Gancho exacto: «{sheet.hook}»</p>
      <ol aria-label="Tomas a grabar">
        {sheet.takes.map((t) => (
          <li key={t.n}>
            <strong>{ROLE_LABEL[t.role] ?? t.role}</strong> · {t.seconds} s · {t.framing}.
            <br />Diga: «{t.say}»
            <br /><span className="muted">Mire: {t.look_at}. Muestre: {t.show}. En pantalla: «{t.on_screen}»</span>
          </li>
        ))}
      </ol>
      <p><strong>Tomas de apoyo sugeridas:</strong></p>
      <ul>{sheet.b_roll.map((b) => <li key={b}>{b}</li>)}</ul>
      <p><strong>Audio:</strong> {sheet.audio.note}</p>
      <p><strong>Orden de montaje:</strong> {sheet.edit_order.join(" → ")}</p>
      <p><strong>Portada:</strong> texto «{sheet.cover.text}» · {sheet.cover.frame}</p>
      <p><strong>Texto de la publicación:</strong> {sheet.caption}</p>
      {sheet.hashtags.length ? <p><strong>Hashtags:</strong> {sheet.hashtags.join(" ")}</p> : null}
      <div className="row">
        <button type="button" className="btn" onClick={() => setPrompting(true)}>Abrir teleprompter</button>
      </div>
      {prompting ? <Teleprompter takes={sheet.takes} onClose={() => setPrompting(false)} /> : null}
    </details>
  );
}

/** Pantalla completa para grabar con el celular: el texto de la toma en grande y un botón para pasar a la siguiente. */
export function Teleprompter({ takes, onClose }: { takes: PromptTake[]; onClose: () => void }) {
  const [index, setIndex] = useState(0);
  const last = takes.length - 1;
  const take = takes[index]!;
  const next = () => setIndex((i) => Math.min(last, i + 1));
  const prev = () => setIndex((i) => Math.max(0, i - 1));

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "ArrowRight" || e.key === " " || e.key === "PageDown") { e.preventDefault(); next(); }
      else if (e.key === "ArrowLeft" || e.key === "PageUp") { e.preventDefault(); prev(); }
      else if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, last]);

  useEffect(() => {
    // Mantiene la pantalla encendida mientras se graba (si el navegador lo permite).
    let lock: { release: () => Promise<void> } | null = null;
    const wake = (navigator as unknown as { wakeLock?: { request: (t: "screen") => Promise<{ release: () => Promise<void> }> } }).wakeLock;
    wake?.request("screen").then((l) => { lock = l; }).catch(() => undefined);
    return () => { void lock?.release(); };
  }, []);

  return (
    <div role="dialog" aria-modal="true" aria-label="Teleprompter" className="teleprompter"
      style={{ position: "fixed", inset: 0, zIndex: 1000, background: "#000", color: "#fff", display: "flex", flexDirection: "column", padding: "1rem", gap: "1rem" }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <span>{take.label ? `${take.label} · ` : ""}Toma {take.n} · {index + 1} de {takes.length} · {ROLE_LABEL[take.role] ?? take.role} · {take.seconds} s</span>
        <button type="button" className="btn" onClick={onClose}>Cerrar</button>
      </div>
      <div style={{ flex: 1, display: "flex", alignItems: "center", justifyContent: "center", textAlign: "center", fontSize: "clamp(1.8rem, 7vw, 3.4rem)", lineHeight: 1.25, fontWeight: 600 }} aria-live="polite">
        {take.say}
      </div>
      <div style={{ textAlign: "center", opacity: 0.8, fontSize: "1rem" }}>
        {take.framing}. {take.look_at}. En pantalla: «{take.on_screen}»
      </div>
      <div style={{ display: "flex", gap: "1rem" }}>
        <button type="button" className="btn" style={{ flex: 1, minHeight: "4rem", fontSize: "1.2rem" }} onClick={prev} disabled={index === 0}>Anterior</button>
        <button type="button" className="btn" style={{ flex: 2, minHeight: "4rem", fontSize: "1.2rem" }} onClick={next} disabled={index === last}>
          {index === last ? "Última toma" : "Siguiente toma"}
        </button>
      </div>
    </div>
  );
}
