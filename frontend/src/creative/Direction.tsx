// Plantilla «Dirección de arte»: el servidor elige la composición (slide.layout) según la intención.
// Aquí solo se disponen los mismos bloques (logo, texto aprobado, visual, llamada) de formas distintas.
import { Arrow, Checklist, Conversation, Focus, Glyph, Paths, Pick, Pile, Pipeline, topicOf } from "./art";

type Props = {
  layout: string; headline: string; body: string; cta: string; role: string; concept: string;
  photo: string | null; photos: string[]; mark: React.ReactNode; folio: React.ReactNode; linked: (t: string) => React.ReactNode;
};

const BY_ROLE: Record<string, () => React.ReactNode> = { gancho: Paths, problema: Pile, posibilidades: Pipeline, evaluacion: Checklist };
const BY_CONCEPT: Record<string, () => React.ReactNode> = {
  flujo_conectado: Pipeline, clasificacion: Pick, conversacion: Conversation, evaluacion: Focus, red_modular: Paths,
};
/** Composiciones donde la foto es apoyo: el diagrama sigue siendo el protagonista. */
const SECONDARY = new Set(["post-infografia", "car-posibilidades-diagrama"]);
const NO_VISUAL = new Set(["car-evaluacion-pasos"]);
const ICON_ONLY = new Set(["post-tipografica", "car-cierre-tipografico", "hor-declaracion"]);
const ICON_FALLBACK = new Set(["post-recuadro", "hor-editorial"]);

const COLLAGE = new Set(["post-collage", "car-problema-fotocollage"]);

const questions = (text: string) => text.split(/(?<=[.!?])\s+/).filter(Boolean);

function Title({ text, linked }: { text: string; linked: (t: string) => React.ReactNode }) {
  const words = text.split(" ");
  if (words.length < 4 || text.includes("://")) return <h1>{linked(text)}</h1>;
  const cut = words.length - (words[words.length - 1]!.length > 10 ? 1 : 2);
  return <h1>{words.slice(0, cut).join(" ")} <em>{words.slice(cut).join(" ")}</em></h1>;
}

export function Direction({ layout, headline, body, cta, role, concept, photo, photos, mark, folio, linked }: Props) {
  const contact = cta.match(/^(.*?)\s*(https?:\/\/\S+)$/);
  const closing = layout === "car-cierre-tipografico";
  const steps = layout === "car-evaluacion-pasos" ? questions(body) : [];
  const secondary = SECONDARY.has(layout);
  const topic = topicOf(`${headline} ${body}`);
  const Drawing = (role ? BY_ROLE[role] : BY_CONCEPT[concept]) ?? Pipeline;
  const icon = <span className="icon"><Glyph topic={topic} /></span>;
  let visual: React.ReactNode = null;
  if (COLLAGE.has(layout)) {
    // Tres piezas siempre distintas: fotos diferentes primero; los huecos se completan con dibujo e icono.
    const tiles: React.ReactNode[] = photos.slice(0, 3).map((src) => <img key={src.slice(-48)} className="shot" src={src} alt="" />);
    if (tiles.length < 3) tiles.push(<Drawing key="dibujo" />);
    if (tiles.length < 3) tiles.push(<span key="icono" className="icon"><Glyph topic={topic} /></span>);
    if (tiles.length < 3) tiles.push(<span key="icono-2" className="icon"><Glyph topic="flow" /></span>);
    visual = tiles.map((tile, i) => <div key={i} className={`tile tile-${i + 1}`}>{tile}</div>);
  } else if (ICON_ONLY.has(layout)) visual = icon;
  else if (!NO_VISUAL.has(layout)) {
    visual = photo && !secondary ? <img className="shot" src={photo} alt="" /> : ICON_FALLBACK.has(layout) ? icon : <Drawing />;
  }
  return (
    <div className="fg">
      <header>{mark}</header>
      {visual ? <div className="visual">{visual}</div> : null}
      {photo && secondary ? <img className="mini" src={photo} alt="" /> : null}
      <main data-fit="">
        {headline ? <Title text={headline} linked={linked} /> : null}
        {steps.length > 1 ? (
          <ol className="body steps">{steps.map((s, i) => <li key={s}><b aria-hidden="true">{i + 1}</b><span>{s}</span></li>)}</ol>
        ) : body ? <p className="body">{linked(body)}</p> : null}
        {closing && contact ? <p className="body kicker">{contact[1]}</p> : null}
      </main>
      <footer>
        {closing && contact ? <span className="cta big"><span className="url">{contact[2]}</span><Arrow /></span>
          : cta ? <span className="cta"><span>{linked(cta)}</span><Arrow /></span>
          : role === "gancho" ? <span className="next"><Arrow /></span> : <span />}
        {folio}
      </footer>
    </div>
  );
}
