import { useState, type FormEvent } from "react";
import { campaigns, describeError, type CampaignInput, type IntakeProposal } from "./api";
import { useSession } from "./session";

const CHANNEL_LABEL: Record<string, string> = {
  email: "Correo",
  instagram: "Instagram",
  facebook: "Facebook",
  linkedin: "LinkedIn",
  whatsapp: "WhatsApp",
  sitio_web: "Sitio web",
  anuncios: "Anuncios",
};

/** Fase 15a: una frase libre -> brief propuesto. Solo pregunta lo que falta; no crea nada hasta confirmar. */
export function NewCampaignAssistant({
  busy,
  onCreate,
  onManual,
  onCancel,
}: {
  busy: boolean;
  onCreate: (body: CampaignInput) => void;
  onManual: () => void;
  onCancel: () => void;
}) {
  const { run } = useSession();
  const [text, setText] = useState("");
  const [productId, setProductId] = useState<string>("");
  const [startDate, setStartDate] = useState("");
  const [quota, setQuota] = useState("");
  const [proposal, setProposal] = useState<IntakeProposal | null>(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function analyze(event?: FormEvent) {
    event?.preventDefault();
    if (!text.trim()) return;
    setWorking(true);
    setError(null);
    try {
      setProposal(
        await run((s) =>
          campaigns.intake(s, {
            text: text.trim(),
            ...(productId ? { product_version_id: productId } : {}),
            ...(startDate ? { start_date: startDate } : {}),
            ...(quota ? { quota: Number(quota) } : {}),
          }),
        ),
      );
    } catch (e) {
      setError(describeError(e));
    } finally {
      setWorking(false);
    }
  }

  const missing = proposal?.questions ?? [];
  const asks = (key: string) => missing.some((q) => q.key === key);

  return (
    <div className="panel form" aria-labelledby="assistant-title">
      <h3 id="assistant-title">Cuénteme qué necesita lograr</h3>
      <p className="muted">
        Escriba una frase, por ejemplo: «Necesito vender el diplomado de IA Estratégica, inicio el 15 de enero». Reconoceré el producto en su información
        aprobada y le preguntaré solo lo que falte. Nada se crea hasta que usted confirme.
      </p>
      <form className="form" onSubmit={(e) => void analyze(e)}>
        <label>
          <span>Su frase</span>
          <textarea value={text} maxLength={1000} rows={3} onChange={(e) => setText(e.target.value)} placeholder="Necesito vender…" />
        </label>
        <div className="row">
          <button type="submit" className="btn btn-primary" disabled={working || !text.trim()}>
            {working ? "Analizando…" : proposal ? "Volver a analizar" : "Armar la campaña"}
          </button>
          <button type="button" className="btn btn-quiet" onClick={onManual}>
            Prefiero el formulario completo
          </button>
          <button type="button" className="btn btn-quiet" onClick={onCancel}>
            Cancelar
          </button>
        </div>
      </form>
      {error ? (
        <p className="notice notice-error" role="alert">
          {error}
        </p>
      ) : null}

      {proposal ? (
        <section aria-label="Propuesta de campaña" className="form">
          {asks("product") ? (
            <label>
              <span>{missing.find((q) => q.key === "product")?.prompt}</span>
              {missing.find((q) => q.key === "product")?.options.length ? (
                <select value={productId} onChange={(e) => setProductId(e.target.value)}>
                  <option value="">Elija una opción…</option>
                  {missing
                    .find((q) => q.key === "product")
                    ?.options.map((o) => (
                      <option key={o.version_id} value={o.version_id}>
                        {o.title}
                      </option>
                    ))}
                </select>
              ) : null}
            </label>
          ) : null}
          {asks("start_date") ? (
            <label>
              <span>{missing.find((q) => q.key === "start_date")?.prompt} (opcional)</span>
              <input type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} />
            </label>
          ) : null}
          {asks("quota") ? (
            <label>
              <span>{missing.find((q) => q.key === "quota")?.prompt} (opcional)</span>
              <input type="number" min={1} max={9999} value={quota} onChange={(e) => setQuota(e.target.value)} />
            </label>
          ) : null}
          {missing.length ? (
            <button type="button" className="btn" onClick={() => void analyze()} disabled={working}>
              Actualizar propuesta
            </button>
          ) : null}

          <dl className="facts">
            <dt>Producto</dt>
            <dd>{proposal.product?.title ?? "Pendiente de elegir"}</dd>
            <dt>Objetivo</dt>
            <dd>{proposal.objective}</dd>
            <dt>Público</dt>
            <dd>
              {proposal.audience}
              {proposal.audience_source === "supuesto" ? " (suposición: cargue el público en Productos y servicios)" : proposal.audience_source === "empresa" ? " (público de la empresa)" : ""}
            </dd>
            <dt>Canales</dt>
            <dd>
              {proposal.channels.map((c) => CHANNEL_LABEL[c] ?? c).join(", ")}
              {proposal.channels_assumed ? " (sugeridos; puede cambiarlos en el formulario completo)" : ""}
            </dd>
            <dt>Presupuesto</dt>
            <dd>Sin presupuesto (piloto)</dd>
          </dl>
          <button
            type="button"
            className="btn btn-primary"
            disabled={!proposal.ready || busy}
            onClick={() =>
              onCreate({
                name: proposal.name,
                objective: proposal.objective,
                audience: proposal.audience,
                channels: proposal.channels,
                budget_amount: null,
                budget_currency: null,
              })
            }
          >
            {busy ? "Creando…" : "Crear campaña"}
          </button>
        </section>
      ) : null}
    </div>
  );
}
