import type { ReactNode } from "react";

/** Pantalla o bloque vacío, de aviso o de error: dice qué pasa y ofrece una acción clara. */
export function EmptyState({
  title,
  children,
  tone = "info",
  action,
  level = 2,
}: {
  title: string;
  children?: ReactNode;
  tone?: "info" | "warning" | "danger";
  action?: ReactNode;
  level?: 2 | 3;
}) {
  const Heading = level === 2 ? "h2" : "h3";
  return (
    <section className={`state state-${tone}`} role={tone === "danger" ? "alert" : "status"}>
      <Heading>{title}</Heading>
      {children ? <p>{children}</p> : null}
      {action ? <div className="state-action">{action}</div> : null}
    </section>
  );
}
