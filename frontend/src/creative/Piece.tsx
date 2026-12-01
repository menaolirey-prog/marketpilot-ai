// Plantillas de piezas publicitarias. Se dibujan en un lienzo de 1080 px de ancho (reel: 1080×1920);
// el exportador cambia solo la escala. El texto llega de contenido aprobado y nunca se reescribe.
import type { CSSProperties } from "react";
import { Campaign } from "./Campaign";
import { Direction } from "./Direction";
import { Visual } from "./Visual";

export type Layer = "all" | "bg" | "fg";

export type PieceData = {
  template: "editorial" | "comercial" | "minimal" | "infografica" | "campana" | "direccion";
  width: number;
  height: number;
  brand: { name: string; background: string; text: string; accent: string; onAccent: string; accentText?: string; logo: string | null };
  /** role: función narrativa de la lámina; art: concepto visual de una pieza única. */
  slide: { headline: string; body: string; cta: string; role?: string; art?: string; layout?: string };
  /** Posición dentro del carrusel o del reel: [actual, total]. */
  number: [number, number] | null;
  photo: string | null;
  photos?: string[];
  mirror?: boolean;
  focus?: number[][];
  captions?: boolean;
  layer: Layer;
};

type Variant = "single" | "cover" | "lede" | "ink" | "column" | "closing";
const MIDDLE = ["lede", "ink", "column"] as const;

const BY_ROLE: Record<string, Variant> = { gancho: "cover", problema: "lede", posibilidades: "ink", evaluacion: "column", cta: "closing" };

export function variantOf(d: PieceData): Variant {
  const { headline, body, cta, role } = d.slide;
  if (role && BY_ROLE[role]) return BY_ROLE[role];
  if (cta && !headline && !body) return "closing";
  if (headline && !body && !cta) return "cover";
  if (!headline && body && !cta) return MIDDLE[Math.max(0, (d.number?.[0] ?? 2) - 2) % 3] ?? "lede";
  return "single";
}

/** Las direcciones web nunca se parten entre líneas: si no caben, el ajuste reduce la tipografía. */
function linked(text: string) {
  return text.split(/(https?:\/\/\S+)/).map((part, i) => (i % 2 ? <span key={i} className="url">{part}</span> : part));
}

function Mark({ d }: { d: PieceData }) {
  const { logo, name } = d.brand;
  return logo ? <span className="mark mark-logo"><img src={logo} alt="" /></span> : <span className="mark mark-name">{name}</span>;
}

export function Piece({ d }: { d: PieceData }) {
  const variant = variantOf(d);
  const { headline, body, cta } = d.slide;
  const shape = d.height / d.width > 1.5 ? "reel" : d.width > d.height ? "wide" : d.width === d.height ? "square" : "tall";
  const boxed = Boolean(d.photo) && !["infografica", "campana", "direccion"].includes(d.template);
  const style = {
    width: d.width, height: d.height,
    "--paper": d.brand.background, "--ink": d.brand.text, "--accent": d.brand.accent, "--on-accent": d.brand.onAccent, "--accent-text": d.brand.accentText ?? d.brand.onAccent,
  } as CSSProperties;
  return (
    <div className={`piece t-${d.template} v-${variant} s-${shape} l-${d.layer}${d.mirror ? " mirror" : ""}${d.captions ? " captions" : ""}${d.slide.layout ? ` L-${d.slide.layout}` : ""}${d.slide.role ? " narrative" : ""}${d.photo ? "" : " no-photo"}${boxed ? " has-photo" : ""}`} style={style}>
      <div className="bg">
        {boxed ? <img className="photo" src={d.photo!} alt="" /> : null}
        {d.photo && d.template === "campana" && ["single", "cover", "closing"].includes(variant) ? <><img className="hero" src={d.photo} alt="" /><span className="scrim" /></> : null}
        <i className="shape-a" />
        <i className="shape-b" />
        {d.number && variant !== "cover" && variant !== "closing" ? <span className="ghost">{String(d.number[0]).padStart(2, "0")}</span> : null}
      </div>
      {d.template === "direccion" ? (
        <Direction layout={d.slide.layout ?? ""} headline={headline} body={body} cta={cta} role={d.slide.role ?? ""} concept={d.slide.art ?? ""}
          photo={d.photo} photos={d.photos ?? (d.photo ? [d.photo] : [])} mark={<Mark d={d} />} linked={linked}
          folio={d.number ? <span className="folio">{d.number[0]}<em>/{d.number[1]}</em></span> : null} />
      ) : d.template === "campana" ? (
        <Campaign headline={headline} body={body} cta={cta} role={d.slide.role ?? ""} concept={d.slide.art ?? ""} hasPhoto={Boolean(d.photo)} variant={variant} shape={shape} mark={<Mark d={d} />} linked={linked}
          folio={d.number ? <span className="folio">{d.number[0]}<em>/{d.number[1]}</em></span> : null} />
      ) : d.template === "infografica" ? (
        <Visual headline={headline} body={body} cta={cta} variant={variant} shape={shape} mark={<Mark d={d} />} photo={d.photo} linked={linked}
          folio={d.number ? <span className="folio">{d.number[0]}<em>/{d.number[1]}</em></span> : null} />
      ) : (
      <div className="fg">
        <header><Mark d={d} /></header>
        <main data-fit="">
          {headline ? <h1>{linked(headline)}</h1> : null}
          {body ? <p className="body">{linked(body)}</p> : null}
          {variant === "closing" ? <h1>{linked(cta)}</h1> : null}
        </main>
        <footer>
          {cta && variant !== "closing" ? <span className="cta">{linked(cta)}</span> : <span />}
          {d.number ? <span className="folio">{d.number[0]}<em>/{d.number[1]}</em></span> : null}
        </footer>
      </div>
      )}
    </div>
  );
}
