// Plantilla «Infográfica corporativa»: el texto aprobado se muestra palabra por palabra; solo cambia su
// disposición (entradilla y tarjetas). Todo el dibujo vive en la capa de texto para animarse en el reel.
import { Arrow, Conversation, Glyph, Paths, Pipeline, PipelineTall, topicOf } from "./art";

const sentences = (text: string) => text.split(/(?<=[.!?])\s+/).filter(Boolean);

/** «Entradilla: frase. Frase.» pasa a entradilla + una tarjeta por frase, sin quitar ni añadir nada. */
export function structure(body: string): { lead: string; items: string[] } {
  const colon = body.indexOf(": ");
  const lead = colon > 0 && colon < 90 ? body.slice(0, colon + 1) : "";
  return { lead, items: sentences(lead ? body.slice(colon + 2) : body) };
}

/** Resalta las últimas palabras del titular sin partir ni alterar el texto. */
function Headline({ text, linked }: { text: string; linked: (t: string) => React.ReactNode }) {
  const words = text.split(" ");
  if (words.length < 3 || text.includes("://")) return <h1>{linked(text)}</h1>;
  const cut = words.length - (words[words.length - 1]!.length > 8 ? 1 : 2);
  return <h1>{words.slice(0, cut).join(" ")} <em>{words.slice(cut).join(" ")}</em></h1>;
}

type Props = {
  headline: string; body: string; cta: string; variant: string; shape: string;
  mark: React.ReactNode; folio: React.ReactNode; photo: string | null; linked: (t: string) => React.ReactNode;
};

export function Visual({ headline, body, cta, variant, shape, mark, folio, photo, linked }: Props) {
  const { lead, items } = structure(body);
  const topic = topicOf(`${headline} ${body}`);
  const asCards = variant !== "single" ? items.length > 1 : false;
  const statement = body && !asCards && variant !== "single";
  let art: React.ReactNode = null;
  if (photo) art = <img className="v-photo" src={photo} alt="" />;
  else if (variant === "cover" || variant === "single") art = shape === "wide" ? <PipelineTall /> : <Pipeline />;
  else if (statement) art = topic === "chat" ? <Conversation /> : topic === "branch" ? <Paths /> : <Pipeline />;

  const contact = cta.match(/^(.*?)\s*(https?:\/\/\S+)$/);
  return (
    <div className="fg">
      <header>{mark}</header>
      <main data-fit="">
        {variant === "closing" ? (
          <>
            <span className="badge-icon"><Glyph topic="flow" /></span>
            <h1>{contact ? contact[1] : linked(cta)}</h1>
            {contact ? <p className="body url-pill"><span className="url">{contact[2]}</span><Arrow /></p> : null}
          </>
        ) : null}
        {headline ? <Headline text={headline} linked={linked} /> : null}
        {body && variant === "single" ? <p className="body">{linked(body)}</p> : null}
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
