import { useEffect, useState } from "react";
import { campaigns, describeError, REEL_TEMPLATE_LABEL, type Artifact, type CampaignDetail, type ReelHookOption, type StrategyPlan } from "./api";
import { useSession } from "./session";

/** Fase 11b: cinco ganchos para el reel (uno por plantilla de formato), del mejor al peor puntaje. La persona
 *  elige uno; elegir guarda una versión nueva de la estrategia (edición humana, verificada y auditada). Si no
 *  elige, el reel usa la plantilla que corresponde al ángulo elegido. */
export function ReelHookChooser({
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
  const [options, setOptions] = useState<ReelHookOption[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const hasAngles = (plan.angles ?? []).length > 0;

  useEffect(() => {
    if (!hasAngles) return;
    let alive = true;
    run((s) => campaigns.reelHooks(s, campaign.id))
      .then((r) => { if (alive) setOptions(r.options); })
      .catch((e) => { if (alive) setError(describeError(e)); });
    return () => { alive = false; };
  }, [campaign.id, hasAngles, run]);

  if (!hasAngles || options.length === 0) return error ? <p className="notice notice-error" role="alert">{error}</p> : null;
  const chosen = plan.reel_template ?? null;

  async function choose(o: ReelHookOption) {
    setBusy(o.template);
    setError(null);
    try {
      const result = await run((s) => campaigns.editStrategy(s, campaign.id, { ...plan, reel_template: o.template }, campaign.row_version, a.version_no));
      if (result.blocked) setError("El verificador bloqueó el cambio; no se guardó.");
      else onSaved(`Formato del reel elegido: «${REEL_TEMPLATE_LABEL[o.template] ?? o.template}». Se guardó como versión nueva; sigue pendiente de aprobación.`);
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(null);
    }
  }

  return (
    <section className="panel" aria-labelledby={`reel-${a.id}`}>
      <h3 id={`reel-${a.id}`}>Elija el gancho del reel</h3>
      <p className="muted">
        {chosen === null
          ? "Cinco ganchos posibles, del mejor al peor puntaje. Si no elige, el reel usa el formato que corresponde al ángulo elegido."
          : "El reel se escribirá con el formato elegido."}
      </p>
      <div className="grid">
        {options.map((o) => (
          <article key={o.template} className={`subpanel${chosen === o.template ? " chosen" : ""}`} aria-label={`Gancho de reel: ${o.label}`}>
            <strong>{o.label}</strong>
            {chosen === o.template ? <span className="badge state-aprobado"> Elegido</span> : null}
            <p>{o.hook}</p>
            <p className="muted small">{o.score}/12 · {o.reason}</p>
            {canChoose && chosen !== o.template ? (
              <button type="button" className="btn small" disabled={busy !== null} onClick={() => void choose(o)}>
                {busy === o.template ? "Guardando…" : "Elegir este gancho"}
              </button>
            ) : null}
          </article>
        ))}
      </div>
      {error ? <p className="notice notice-error" role="alert">{error}</p> : null}
    </section>
  );
}
