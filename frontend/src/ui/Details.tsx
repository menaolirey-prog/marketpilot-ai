import type { ReactNode } from "react";

/** Lo técnico (identificadores, versiones de agentes, códigos) va aquí, plegado. */
export function Details({ children, summary = "Detalles" }: { children: ReactNode; summary?: string }) {
  return (
    <details className="tech">
      <summary>{summary}</summary>
      <div className="tech-body">{children}</div>
    </details>
  );
}
