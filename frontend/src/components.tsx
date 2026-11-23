import type { ReactNode } from "react";

export const ROLE_LABEL: Record<string, string> = {
  owner: "Propietario",
  admin: "Administrador",
  editor: "Editor",
  approver: "Aprobador",
  viewer: "Lector",
};

export const PERMISSION_LABEL: Record<string, string> = {
  read: "Consultar el espacio de trabajo",
  kb_write: "Editar la base de conocimiento",
  kb_approve: "Aprobar o revocar conocimiento",
  campaign_write: "Crear y editar campañas",
  campaign_approve: "Aprobar estrategia y contenido",
  members_manage: "Gestionar miembros",
  runs_view: "Ver ejecuciones y costos",
  tenant_delete: "Eliminar o exportar la empresa",
};

export function RoleBadge({ role }: { role: string }) {
  return <span className={`badge badge-${role}`}>{ROLE_LABEL[role] ?? role}</span>;
}

type Tone = "info" | "warning" | "danger";

export function StateMessage({
  title,
  children,
  tone = "info",
  action,
}: {
  title: string;
  children?: ReactNode;
  tone?: Tone;
  action?: ReactNode;
}) {
  return (
    <section className={`state state-${tone}`} role={tone === "danger" ? "alert" : "status"}>
      <h2>{title}</h2>
      {children ? <p>{children}</p> : null}
      {action ? <div className="state-action">{action}</div> : null}
    </section>
  );
}

export function Loading({ label = "Cargando…" }: { label?: string }) {
  return (
    <p className="loading" role="status">
      {label}
    </p>
  );
}
