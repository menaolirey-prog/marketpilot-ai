import { useState } from "react";
import { campaigns, describeError, type Artifact, type CampaignDetail, type StrategyPlan } from "./api";
import { useSession } from "./session";

/** Fase 15c: la estrategia propone 3 ángulos y la persona elige uno. Elegir guarda una versión nueva
 *  (edición humana, verificada y auditada); hasta elegir, la estrategia no se puede aprobar. */
export function AngleChooser({
  campaign,
  a,
  canChoose,
  onSaved,
}: {
  campaign: CampaignDetail;
  a: Artifact;
  canChoose: boolean;
  onSaved: (message: string) => void;
}) {
  const { run } = useSession();
  const plan = a.body as StrategyPlan;
  const angles = plan.angles ?? [];
  const [busy, setBusy] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  if (angles.length === 0) return null;
  const chosen = plan.chosen_angle ?? null;

  async function choose(index: number) {
    setBusy(index);
    setError(null);
    try {
      const result = await run((s) => campaigns.editStrategy(s, campaign.id, { ...plan, chosen_angle: index }, campaign.row_version, a.version_no));
      if (result.blocked) setError("El verificador bloqueó el cambio; no se guardó.");
      else onSaved(`Ángulo elegido: «${angles[index]?.name ?? ""}». Se guardó como versión nueva; sigue pendiente de aprobación.`);
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(null);
    }
  }

  return (
    <section className="panel" aria-labelledby={`ang-${a.id}`}>
      <h3 id={`ang-${a.id}`}>Elija el ángulo de la campaña</h3>
      <p className="muted">
        {chosen === null
          ? "La estrategia propone tres formas distintas de contar la campaña. Elija una: todo el contenido se escribirá con ese ángulo."
          : "Todo el contenido se escribirá con el ángulo elegido."}
      </p>
      <div className="grid">
        {angles.map((angle, index) => (
          <article key={angle.name} className={`subpanel${chosen === index ? " chosen" : ""}`} aria-label={`Ángulo ${index + 1}: ${angle.name}`}>
            <strong>{angle.name}</strong>
            {chosen === index ? <span className="badge state-aprobado"> Elegido</span> : null}
            <p>{angle.idea}</p>
            <p className="muted small">Gancho: {angle.hook}</p>
            {canChoose && chosen !== index ? (
              <button type="button" className="btn small" disabled={busy !== null} onClick={() => void choose(index)}>
                {busy === index ? "Guardando…" : "Elegir este ángulo"}
              </button>
            ) : null}
          </article>
        ))}
      </div>
      {error ? (
        <p className="notice notice-error" role="alert">
          {error}
        </p>
      ) : null}
    </section>
  );
}
