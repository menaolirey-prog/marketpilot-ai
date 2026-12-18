import type { ReactNode } from "react";

/** Cuadrícula de miniaturas: "sm" para láminas y fotos, "lg" para piezas que se revisan una a una. */
export function MediaGrid({ children, size = "sm", label }: { children: ReactNode; size?: "sm" | "lg"; label?: string }) {
  return (
    <div className={`gallery${size === "lg" ? " gallery-lg" : ""}`} role={label ? "group" : undefined} aria-label={label}>
      {children}
    </div>
  );
}
