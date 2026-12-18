import type { ReactNode } from "react";

/** Una cifra con su etiqueta. Con onClick lleva a la pantalla donde se puede comprobar. */
export function StatCard({
  value,
  label,
  hint,
  onClick,
  tone,
}: {
  value: ReactNode;
  label: ReactNode;
  hint?: ReactNode;
  onClick?: () => void;
  tone?: "attention";
}) {
  const body = (
    <>
      <strong className="num">{value}</strong>
      <span>{label}</span>
      {hint ? <span className="stat-hint">{hint}</span> : null}
    </>
  );
  const cls = `stat${tone ? ` stat-${tone}` : ""}`;
  return onClick ? (
    <button type="button" className={cls} onClick={onClick}>{body}</button>
  ) : (
    <div className={cls}>{body}</div>
  );
}

/** Fila de cifras que comparten bordes. */
export function StatRow({ children, label }: { children: ReactNode; label?: string }) {
  return <div className="stats" role={label ? "group" : undefined} aria-label={label}>{children}</div>;
}
