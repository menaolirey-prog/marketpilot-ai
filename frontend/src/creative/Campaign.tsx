// Plantilla «Campaña»: la fotografía aprobada es la base de la composición (capa de fondo) y el texto
// aprobado se muestra palabra por palabra encima. Cada lámina del carrusel tiene su propia puesta en escena.
import { Arrow, Checklist, Conversation, Focus, Glyph, Paths, Pick, Pile, Pipeline, topicOf } from "./art";
import { structure } from "./Visual";

type Props = {
  headline: string; body: string; cta: string; variant: string; shape: string;
  role: string; concept: string; hasPhoto: boolean;
  mark: React.ReactNode; folio: React.ReactNode; linked: (t: string) => React.ReactNode;
};

/** Resalta el final del titular: tras los dos puntos, o sus últimas palabras. No altera el texto. */
function Headline({ text, linked }: { text: string; linked: (t: string) => React.ReactNode }) {
  const colon = text.indexOf(": ");
  if (colon > 0 && !text.includes("://")) return <h1>{text.slice(0, colon + 1)} <em>{text.slice(colon + 2)}</em></h1>;
  const words = text.split(" ");
  if (words.length < 4 || text.includes("://")) return <h1>{linked(text)}</h1>;
  const cut = words.length - (words[words.length - 1]!.length > 10 ? 1 : 2);
  return <h1>{words.slice(0, cut).join(" ")} <em>{words.slice(cut).join(" ")}</em></h1>;
}

const CONCEPT_ART: Record<string, () => React.ReactNode> = {
  // Single pieces have their own drawings, never the ones carousel slides use by role.
  flujo_conectado: Pipeline, clasificacion: Pick, conversacion: Conversation, evaluacion: Focus, red_modular: Paths,
};
const ROLE_ART: Record<string, () => React.ReactNode> = { problema: Pile, posibilidades: Pipeline, evaluacion: Checklist };

export function Campaign({ headline, body, cta, role, concept, hasPhoto, variant, shape, mark, folio, linked }: Props) {
  const { lead, items } = structure(body);
  const asCards = !role && variant !== "single" && items.length > 1;
  const statement = !role && Boolean(body) && !asCards && variant !== "single";
  const topic = topicOf(body);
  const contact = cta.match(/^(.*?)\s*(https?:\/\/\S+)$/);
  const Drawing = role
    ? ROLE_ART[role] ?? (variant === "cover" && !hasPhoto ? Paths : undefined)
    : variant === "single" && !hasPhoto ? CONCEPT_ART[concept]
    : !statement ? undefined : topic === "chat" ? Conversation : topic === "branch" ? Paths : Pipeline;
  const art = Drawing ? <Drawing /> : null;
  return (
    <div className="fg">
      <header>{mark}</header>
      <main data-fit="">
        {variant === "closing" && !role ? <h1>{contact ? contact[1] : linked(cta)}</h1> : null}
        {headline ? <Headline text={headline} linked={linked} /> : null}
        {body && (variant === "single" || role) ? <p className="body">{linked(body)}</p> : null}
        {variant === "closing" && role && contact ? <p className="body kicker">{contact[1]}</p> : null}
        {variant === "closing" && contact ? <p className="body url-pill"><span className="url">{contact[2]}</span><Arrow /></p> : null}
        {variant === "closing" && role && !contact ? <p className="body kicker">{linked(cta)}</p> : null}
        {asCards ? (
          <div className="body cards">
            {lead ? <p className="lead">{lead}</p> : null}
            <ul>
              {items.map((item) => (
                <li key={item}><span className="chip"><Glyph topic={topicOf(item)} /></span><span>{item}</span></li>
              ))}
            </ul>
          </div>
        ) : null}
        {statement ? <p className="body statement">{linked(body)}</p> : null}
      </main>
      {art ? <div className="art-box">{art}</div> : null}
      <footer>
        {cta && variant !== "closing" ? <span className="cta"><span>{linked(cta)}</span><Arrow /></span> : variant === "cover" ? <span className="next"><Arrow /></span> : <span />}
        {shape === "wide" ? null : folio}
      </footer>
    </div>
  );
}
