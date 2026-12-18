import type { CSSProperties } from "react";

/**
 * Barra proporcional (embudo, consumo, flujo). El ancho es un dato, no un estilo:
 * se pasa como variable CSS desde este único componente, sin estilos sueltos en las pantallas.
 */
export function Meter({ value, max = 100, className = "meter", hot = false }: { value: number; max?: number; className?: string; hot?: boolean }) {
  const pct = max > 0 ? Math.min(100, Math.max(0, (100 * value) / max)) : 0;
  return <span className={`${className}${hot ? " meter-hot" : ""}`} style={{ "--pct": `${pct}%` } as CSSProperties} aria-hidden="true" />;
}

/** Muestra de color de un kit de marca: el color es el dato. */
export function Swatch({ color, label }: { color: string; label?: string }) {
  return <span className="swatch" style={{ "--swatch": color } as CSSProperties} title={label ?? color} />;
}
