// Plantillas de piezas publicitarias. Se dibujan en un lienzo de 1080 px de ancho (reel: 1080×1920);
// el exportador cambia solo la escala. El texto llega de contenido aprobado y nunca se reescribe.
import type { CSSProperties } from "react";
import { Visual } from "./Visual";

export type Layer = "all" | "bg" | "fg";

export type PieceData = {
  template: "editorial" | "comercial" | "minimal" | "infografica";
  width: number;
  height: number;
  brand: { name: string; background: string; text: string; accent: string; onAccent: string; logo: string | null };
  slide: { headline: string; body: string; cta: string };
  /** Posición dentro del carrusel o del reel: [actual, total]. */
  number: [number, number] | null;
  photo: string | null;
  layer: Layer;
};

type Variant = "single" | "cover" | "lede" | "ink" | "column" | "closing";
const MIDDLE = ["lede", "ink", "column"] as const;

export function variantOf(d: PieceData): Variant {
  const { headline, body, cta } = d.slide;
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
  const style = {
    width: d.width, height: d.height,
    "--paper": d.brand.background, "--ink": d.brand.text, "--accent": d.brand.accent, "--on-accent": d.brand.onAccent,
  } as CSSProperties;
  return (
    <div className={`piece t-${d.template} v-${variant} s-${shape} l-${d.layer}${d.photo && d.template !== "infografica" ? " has-photo" : ""}`} style={style}>
      <div className="bg">
        {d.photo && d.template !== "infografica" ? <img className="photo" src={d.photo} alt="" /> : null}
        <i className="shape-a" />
        <i className="shape-b" />
        {d.number && variant !== "cover" && variant !== "closing" ? <span className="ghost">{String(d.number[0]).padStart(2, "0")}</span> : null}
      </div>
      {d.template === "infografica" ? (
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
