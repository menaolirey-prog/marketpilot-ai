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

const MESSAGES: Record<string, string> = {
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
