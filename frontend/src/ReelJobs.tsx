// Cola de reels: el video se genera en segundo plano, uno a la vez. Aquí se ve el estado y el progreso.
import { useEffect, useRef, useState } from "react";
import { describeError, reelJobs, type ReelJob } from "./api";
import { useSession } from "./session";

const STATUS: Record<ReelJob["status"], string> = { en_cola: "En cola", procesando: "Generando", completado: "Listo", fallido: "Falló", cancelado: "Cancelado" };
const ERROR: Record<string, string> = {
  insufficient_memory: "memoria insuficiente en el servidor",
  content_changed: "el contenido cambió después de aprobarlo",
  source_not_approved: "las piezas ya no están aprobadas",
  requester_without_access: "quien lo pidió ya no tiene acceso",
  interrumpido: "se interrumpió varias veces",
  voice_not_installed: "la voz no está instalada",
};

export function ReelJobs({ campaignId, refreshKey, onFinished }: { campaignId: string; refreshKey: number; onFinished: () => Promise<void> }) {
  const { run, tenant } = useSession();
  const [items, setItems] = useState<ReelJob[]>([]);
  const [error, setError] = useState("");
  const active = useRef(new Set<string>());

  useEffect(() => {
    let stop = false;
    let timer: number | undefined;
    async function tick() {
      try {
        const list = await run((s) => reelJobs.list(s, campaignId));
        if (stop) return;
        setItems(list);
        const now = new Set(list.filter((j) => j.status === "en_cola" || j.status === "procesando").map((j) => j.id));
        const finished = [...active.current].some((id) => !now.has(id));
        active.current = now;
        if (finished) await onFinished();
        if (now.size) timer = window.setTimeout(() => void tick(), 4000);
      } catch (e) {
        if (!stop) setError(describeError(e));
      }
    }
    void tick();
    return () => { stop = true; window.clearTimeout(timer); };
  }, [run, campaignId, refreshKey, onFinished, tenant?.id]);

  const recent = items.filter((j) => j.status !== "completado").slice(0, 5);
  if (!recent.length && !error) return null;
  return (
    <section className="reel-jobs" aria-live="polite" aria-label="Reels en proceso">
      {error ? <p className="notice notice-error">{error}</p> : null}
      {recent.map((j) => (
        <div key={j.id} className="reel-job">
          <span>{STATUS[j.status]}{j.voice_id ? ` · voz ${j.voice_id}` : ""}</span>
          {j.status === "procesando" || j.status === "en_cola" ? (
            <progress max={100} value={j.status === "en_cola" ? undefined : j.progress} aria-label="Progreso del reel" />
          ) : null}
          <span className="muted small">
            {j.status === "fallido" ? (ERROR[j.error_code ?? ""] ?? j.error_code) : j.stage}
            {j.attempts > 1 ? ` · intento ${j.attempts}` : ""}
          </span>
          {j.status === "en_cola" && tenant?.role !== "viewer" ? (
            <button type="button" className="btn small" onClick={() => void run((s) => reelJobs.cancel(s, j.id)).then(() => run((s) => reelJobs.list(s, campaignId))).then(setItems).catch((e: unknown) => setError(describeError(e)))}>Cancelar</button>
          ) : null}
        </div>
      ))}
    </section>
  );
}
