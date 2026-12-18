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

/** Compatibilidad: las pantallas antiguas usan StateMessage; es el mismo EmptyState de ui/. */
export { EmptyState as StateMessage } from "./ui";

export function Loading({ label = "Cargando…" }: { label?: string }) {
  return (
    <p className="loading" role="status">
      {label}
    </p>
  );
}

const RUN_STATUS: Record<string, [string, string]> = {
  ok: ["Completada", "badge-ok"],
  en_curso: ["En curso", "badge-muted"],
  iniciado: ["En curso", "badge-muted"],
  bloqueado: ["Detenida por una regla", "badge-attention"],
  error: ["Con error", "badge-danger"],
  timeout: ["Sin respuesta a tiempo", "badge-danger"],
  budget_rejected: ["Sin presupuesto", "badge-danger"],
};

/** Estado de una ejecución de IA en lenguaje de negocio. */
export function RunStatusBadge({ status }: { status: string }) {
  const [label, tone] = RUN_STATUS[status] ?? [status, ""];
  return <span className={`badge ${tone}`}>{label}</span>;
}

export function runStatusLabel(status: string): string {
  return (RUN_STATUS[status]?.[0] ?? status).toLowerCase();
}

/** IA real o simulada. */
export function ModeBadge({ mode }: { mode: string | null | undefined }) {
  if (!mode) return null;
  const live = mode === "LIVE";
  return (
    <span className={`badge ${live ? "badge-ok" : "badge-muted"}`} title={live ? "Ejecución con proveedor real" : "Proveedor simulado (demostración)"}>
      {live ? "IA real" : "Simulado"}
    </span>
  );
}
