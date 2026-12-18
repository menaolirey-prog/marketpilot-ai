import type { ReactNode } from "react";

/** Cabecera de pantalla: título, una línea que explica para qué sirve y, a la derecha, la acción principal. */
export function PageHeader({
  title,
  description,
  actions,
  id,
  level = 2,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  id?: string;
  /** 2 para una pantalla; 3 para el detalle dentro de una pantalla. */
  level?: 2 | 3;
}) {
  const Heading = level === 2 ? "h2" : "h3";
  return (
    <header className="page-head">
      <div>
        <Heading id={id}>{title}</Heading>
        {description ? <p className="muted">{description}</p> : null}
      </div>
      {actions ? <div className="page-actions">{actions}</div> : null}
    </header>
  );
}
