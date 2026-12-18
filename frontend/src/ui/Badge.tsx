import type { ReactNode } from "react";

export type BadgeTone = "neutral" | "muted" | "accent" | "ok" | "attention" | "danger";

/** Etiqueta corta de estado, en minúscula inicial. "attention" solo para lo que espera a una persona. */
export function Badge({ children, tone = "neutral", title }: { children: ReactNode; tone?: BadgeTone; title?: string }) {
  return <span className={`badge${tone === "neutral" ? "" : ` badge-${tone}`}`} title={title}>{children}</span>;
}
