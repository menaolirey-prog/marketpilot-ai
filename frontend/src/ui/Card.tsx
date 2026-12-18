import type { ReactNode } from "react";

/** Contenedor para lo que se puede tocar o aprobar. El resto de la pantalla no lleva tarjeta. */
export function Card({
  title,
  actions,
  children,
  as = "article",
  tone,
  className,
  labelledBy,
}: {
  title?: ReactNode;
  actions?: ReactNode;
  children?: ReactNode;
  as?: "article" | "section" | "div";
  /** "attention" marca lo que espera una aprobación. */
  tone?: "attention" | "danger";
  className?: string;
  labelledBy?: string;
}) {
  const Tag = as;
  const cls = ["panel", tone ? `panel-${tone}` : "", className ?? ""].filter(Boolean).join(" ");
  return (
    <Tag className={cls} aria-labelledby={labelledBy}>
      {title || actions ? (
        <div className="card-head">
          {title ? <h3 id={labelledBy}>{title}</h3> : null}
          {actions ? <div className="card-actions">{actions}</div> : null}
        </div>
      ) : null}
      {children}
    </Tag>
  );
}
