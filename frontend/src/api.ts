export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string) {
    super(code);
    this.status = status;
    this.code = code;
  }
}

export type AuthConfig = {
  enabled: boolean;
  issuer: string | null;
  client_id: string | null;
  authorization_endpoint: string | null;
  token_endpoint: string | null;
  scope: string | null;
};

export type TenantSummary = {
  id: string;
  name: string;
  slug: string;
  role: string;
  status: string;
  selectable: boolean;
};

export type Me = { user_id: string; tenants: TenantSummary[] };

export type Workspace = {
  id: string;
  name: string;
  slug: string;
  is_demo: boolean;
  role: string;
  permissions: string[];
  assignable_roles: string[];
};

export type Member = {
  user_id: string;
  email: string;
  status: string;
  role: string;
  created_at: string;
};

export type KbKeyDate = { label: string; date: string };

export type KbFields = {
  title: string;
  description: string;
  target_audience: string;
  value_proposition: string;
  tone: string;
  authorized_links: string[];
  commercial_restrictions: string[];
  features: string[];
  conditions: string;
  price_amount: string | null;
  price_currency: string | null;
  key_dates: KbKeyDate[];
  valid_from: string | null;
  valid_until: string | null;
  review_due_at: string | null;
};

export type KbEvidence = {
  id: string;
  evidence_type: string;
  reference: string;
  captured_at: string | null;
  checksum: string | null;
  note: string | null;
  registered_by: string;
  created_at: string;
};

export type KbVersion = {
  id: string;
  entry_id: string;
  version_no: number;
  status: string;
  derived: string;
  fields: KbFields;
  created_by: string;
  last_edited_by: string;
  submitted_at: string | null;
  submitted_by: string | null;
  approved_by: string | null;
  approved_at: string | null;
  review_note: string | null;
  rev: number;
  created_at: string;
  evidence: KbEvidence[] | null;
};

export type KbEntry = {
  id: string;
  kind: string;
  key: string;
  latest: KbVersion | null;
  authorized: KbVersion | null;
  versions: KbVersion[] | null;
};

export type KbEvent = {
  id: string;
  version_id: string;
  actor: string;
  action: string;
  from_status: string | null;
  to_status: string | null;
  note: string | null;
  at: string;
};

export type EvidenceInput = {
  evidence_type: string;
  reference: string;
  captured_at?: string | null;
  checksum?: string | null;
  note?: string | null;
};

type Session = { token: string; tenantId?: string };

async function request<T>(method: string, path: string, session: Session | null, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (session) {
    headers["Authorization"] = `Bearer ${session.token}`;
    if (session.tenantId) headers["X-Tenant-Id"] = session.tenantId;
  }
  let response: Response;
  try {
    const init: RequestInit = { method, headers };
    if (body !== undefined) init.body = JSON.stringify(body);
    response = await fetch(`/api${path}`, init);
  } catch {
    throw new ApiError(0, "network");
  }
  if (response.status === 204) return undefined as T;
  let payload: unknown = null;
  try {
    payload = await response.json();
  } catch {
    /* cuerpo no JSON */
  }
  if (!response.ok) {
    const detail = (payload as { detail?: unknown } | null)?.detail;
    throw new ApiError(response.status, typeof detail === "string" ? detail : response.status === 422 ? "validation" : "unknown");
  }
  return payload as T;
}

export const api = {
  authConfig: () => request<AuthConfig>("GET", "/v1/auth/config", null),
  me: (s: Session) => request<Me>("GET", "/v1/me", s),
  workspace: (s: Session) => request<Workspace>("GET", "/v1/workspace", s),
  members: (s: Session) => request<Member[]>("GET", "/v1/members", s),
  addMember: (s: Session, body: { issuer: string; subject: string; role: string }) =>
    request<Member>("POST", "/v1/members", s, body),
  changeRole: (s: Session, userId: string, role: string) =>
    request<Member>("PATCH", `/v1/members/${userId}`, s, { role }),
  revoke: (s: Session, userId: string) => request<void>("DELETE", `/v1/members/${userId}`, s),
};

const kbBase = "/v1/kb";
const kbVersion = (entryId: string, versionId: string, action: string) =>
  `${kbBase}/entries/${entryId}/versions/${versionId}/${action}`;

export const kb = {
  profile: (s: Session) => request<KbEntry | null>("GET", `${kbBase}/profile`, s),
  putProfile: (s: Session, fields: KbFields, rev?: number) =>
    request<KbEntry>("PUT", `${kbBase}/profile`, s, rev === undefined ? { fields } : { fields, rev }),
  entries: (s: Session) => request<KbEntry[]>("GET", `${kbBase}/entries`, s),
  create: (s: Session, kind: string, fields: KbFields) => request<KbEntry>("POST", `${kbBase}/entries`, s, { kind, fields }),
  entry: (s: Session, id: string) => request<KbEntry>("GET", `${kbBase}/entries/${id}`, s),
  history: (s: Session, id: string) => request<KbEvent[]>("GET", `${kbBase}/entries/${id}/history`, s),
  edit: (s: Session, id: string, fields: KbFields, rev?: number) =>
    request<KbEntry>("PUT", `${kbBase}/entries/${id}/draft`, s, rev === undefined ? { fields } : { fields, rev }),
  addEvidence: (s: Session, entryId: string, versionId: string, body: EvidenceInput) =>
    request<KbEvidence>("POST", kbVersion(entryId, versionId, "evidence"), s, body),
  removeEvidence: (s: Session, entryId: string, versionId: string, evidenceId: string) =>
    request<void>("DELETE", kbVersion(entryId, versionId, `evidence/${evidenceId}`), s),
  submit: (s: Session, entryId: string, versionId: string, rev: number) =>
    request<KbEntry>("POST", kbVersion(entryId, versionId, "submit"), s, { rev }),
  approve: (s: Session, entryId: string, versionId: string, rev: number) =>
    request<KbEntry>("POST", kbVersion(entryId, versionId, "approve"), s, { rev }),
  reject: (s: Session, entryId: string, versionId: string, rev: number, note: string) =>
    request<KbEntry>("POST", kbVersion(entryId, versionId, "reject"), s, { rev, note }),
  revoke: (s: Session, entryId: string, versionId: string, note: string) =>
    request<KbEntry>("POST", kbVersion(entryId, versionId, "revoke"), s, { note }),
  approvals: (s: Session) => request<KbEntry[]>("GET", `${kbBase}/approvals`, s),
};

const MESSAGES: Record<string, string> = {
  entry_not_found: "El registro no existe o no tienes acceso.",
  version_not_found: "La versión no existe.",
  evidence_required: "Falta evidencia verificable (documento, URL con fecha y huella, o declaración firmada con responsable).",
  validity_required: "Falta la vigencia: fecha de inicio y, en precios o fechas, fin de vigencia y fecha de revisión.",
  author_cannot_approve: "No puedes aprobar contenido que creaste, editaste o enviaste: lo debe aprobar otra persona.",
  approver_role_required: "Solo un aprobador o propietario puede decidir.",
  not_submitted: "La versión todavía no se ha enviado a aprobación.",
  awaiting_review: "La versión está en revisión y no se puede editar hasta que se decida.",
  open_version_exists: "Ya existe una versión pendiente de este registro.",
  stale_revision: "El contenido cambió desde que lo abriste. Recarga y revisa de nuevo.",
  invalid_state: "La versión ya no está en el estado esperado. Recarga.",
  evidence_only_on_drafts: "Solo se pueden añadir o quitar evidencias en borradores.",
  note_required: "Escribe una nota explicando la decisión.",
  approved_is_immutable: "Una versión aprobada no se modifica: se crea una nueva versión.",
  conflict: "Conflicto con otro cambio simultáneo. Recarga.",
  network: "No se pudo conectar con el servidor.",
  token_expired: "La sesión ha expirado.",
  invalid_token: "La sesión no es válida.",
  missing_token: "Se necesita iniciar sesión.",
  auth_not_configured: "La autenticación aún no está configurada en este entorno.",
  unknown_user: "Tu cuenta todavía no está dada de alta en la plataforma. Contacta con el administrador.",
  user_disabled: "Tu cuenta está deshabilitada.",
  tenant_forbidden: "No perteneces a esa empresa.",
  tenant_inactive: "La empresa está suspendida o archivada.",
  insufficient_role: "Tu rol no permite esta acción.",
  cannot_modify_self: "No puedes modificar ni revocar tu propia membresía.",
  last_owner: "No se puede dejar la empresa sin propietario.",
  already_member: "Esa persona ya es miembro de la empresa.",
  user_not_found: "No existe un usuario dado de alta con esa identidad.",
  user_disabled_target: "El usuario está deshabilitado.",
  member_not_found: "El miembro no existe en esta empresa.",
  forbidden: "La operación fue denegada.",
  validation: "Revisa los datos introducidos.",
};

export function describeError(error: unknown): string {
  if (error instanceof ApiError) return MESSAGES[error.code] ?? "Ocurrió un error inesperado.";
  return "Ocurrió un error inesperado.";
}
