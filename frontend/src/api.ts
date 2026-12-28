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
  /** Solo true en desarrollo local con MARKETPILOT_DEV_LOGIN=1. */
  dev_login?: boolean;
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

export type CampaignInput = {
  name: string;
  objective: string;
  audience: string;
  channels: string[];
  budget_amount: string | null;
  budget_currency: string | null;
};

export type IntakeInput = {
  text: string;
  product_version_id?: string;
  start_date?: string;
  quota?: number;
  channels?: string[];
};

export type IntakeProposal = {
  ready: boolean;
  product: { version_id: string; title: string } | null;
  name: string;
  objective: string;
  audience: string;
  audience_source: "producto" | "empresa" | "supuesto";
  channels: string[];
  channels_assumed: boolean;
  start_date: string | null;
  quota: number | null;
  budget_amount: null;
  questions: { key: "product" | "start_date" | "quota"; prompt: string; required: boolean; options: { version_id: string; title: string }[] }[];
};

export type Campaign = {
  id: string;
  name: string;
  objective: string;
  audience: string;
  channels: string[];
  budget_amount: string | null;
  budget_currency: string | null;
  state: string;
  previous_state: string | null;
  retry_count: number;
  row_version: number;
  created_by: string;
  submitted_by: string | null;
  last_error_code: string | null;
  pending_resume?: { reason: string; resume_at: string } | null;
  created_at: string;
  updated_at: string;
  state_changed_at: string;
  needs_revalidation: boolean;
  stale_reasons: string[];
  autopilot: boolean;
  event_date: string | null;
};

export type CampaignDetail = Campaign & {
  allowed_commands: string[];
  kb_refs: { entry_id: string; version_id: string; kind: string; key: string; version_no: number; stale_reason: string | null }[];
  events: { id: string; command: string; from_state: string; to_state: string; actor: string; row_version: number; payload: Record<string, unknown>; at: string }[];
  simulated_generation: boolean;
  generation_provider: string | null;
};

export type Finding = { piece_id: string; channel: string; field: string; category: string; excerpt: string; reason: string; kb_version_ids: string[] };

export type ClaimCheck = { result: "PASA" | "BLOQUEA"; reason: string; findings: Finding[]; verifier_version: string; checked_at: string };

export type ArtifactRun = {
  status: string;
  tokens_in: number | null;
  tokens_out: number | null;
  cost_estimate: string | null;
  cost_actual: string | null;
  currency: string | null;
  latency_ms: number | null;
};

export type DeclaredClaim = { claim_type: string; text: string; kb_version_id: string };

export type ReelHookOption = { template: string; label: string; hook: string; score: number; reason: string };

export const REEL_TEMPLATE_LABEL: Record<string, string> = {
  tres_errores: "3 errores que…",
  antes_y_despues: "Antes y después",
  pov: "POV",
  mito_o_realidad: "Mito o realidad",
  lo_que_nadie_dice: "Lo que nadie te dice de…",
  tutorial_3_pasos: "Tutorial en 3 pasos",
  pregunta_incomoda: "Pregunta incómoda",
};

export type ContentPiece = {
  schema_version: "content.v1";
  id: string;
  channel: string;
  format: string;
  variant: number;
  headline?: string | null;
  subject?: string | null;
  body: string;
  cta: string;
  hashtags?: string[];
  claims: DeclaredClaim[];
  kb_refs: string[];
  purpose?: string | null;
  visual_concept?: string | null;
  slides?: { role: string; headline: string; body: string }[];
  script?: { say: string; on_screen: string }[];
  reel_template?: string | null;
};

export type ArtUnit = { piece_ref: string; slide: number | null; role: string | null; intent: string; key: string; name: string; family: string; ground: string; image: string; without_photo: string };
export type ArtDirection = { version_no: number; units: ArtUnit[]; notes: { code: string; detail: string }[] };

export type EditorialNote = { code: string; pieces: string[]; detail: string };

export type CalendarEntry = { piece_id: string; week: number; day: string };
export type ContentBundle = { schema_version: "content_bundle.v1"; pieces: ContentPiece[]; calendar?: CalendarEntry[] };

export type StrategyPlan = {
  schema_version: "strategy.v1";
  summary: string;
  verified_facts: { statement: string; kb_version_id: string }[];
  hypotheses: { statement: string; how_to_validate: string }[];
  segments: { name: string; description: string; needs: string[] }[];
  positioning: { statement: string; differentiators: string[] };
  value_messages: { segment: string; message: string; kb_version_ids: string[] }[];
  channels: { channel: string; role: string; rationale: string }[];
  budget_allocation: { channel: string; amount: string; rationale: string }[];
  budget_basis: "propuesta";
  kpis: { name: string; description: string; measurement: string }[];
  risks: { risk: string; mitigation: string }[];
  assumptions: string[];
  recommendations: string[];
  missing_information: string[];
  /** Fase 15c: ausentes en estrategias anteriores. */
  angles?: { name: string; idea: string; hook: string }[];
  chosen_angle?: number | null;
  reel_template?: string | null;
};

export type ShootTake = { n: number; role: string; framing: string; look_at: string; show: string; seconds: number; say: string; on_screen: string };
export type ShootSheet = {
  piece_id: string;
  template: string | null;
  hook: string;
  takes: ShootTake[];
  total_seconds: number;
  b_roll: string[];
  audio: { type: string; note: string };
  edit_order: string[];
  cover: { text: string; frame: string };
  caption: string;
  hashtags: string[];
  best_day: string | null;
};

export type EntryLink = { kind: string; label: string; url: string; code: string };

export type Artifact = {
  id: string;
  entry_links?: Record<string, EntryLink | null>;
  shoot_sheets?: Record<string, ShootSheet>;
  kind: "strategy" | "content";
  version_no: number;
  status: "borrador" | "aprobado" | "reemplazado";
  source: "agent" | "human_edit";
  schema_version: string;
  body: StrategyPlan | ContentBundle;
  editorial_notes?: EditorialNote[];
  active?: boolean;
  submitted?: boolean;
  history?: { event: string; actor: string; at: string }[];
  provider: string | null;
  model: string | null;
  simulated: boolean;
  kb_snapshot_no: number;
  created_by: string | null;
  approved_by: string | null;
  approved_at: string | null;
  created_at: string;
  stale_reasons: string[];
  needs_revalidation: boolean;
  latest_check: ClaimCheck | null;
  run: ArtifactRun | null;
};

export type ProviderStatus = {
  provider: string;
  kind: string;
  usable: boolean;
  integration_status: "simulado" | "no_configurado" | "pendiente_de_validacion" | "habilitado";
  enabled: boolean;
  free_tier_confirmed: boolean;
  key_present: boolean;
  default_model: string | null;
  verified_source: string | null;
  limits: Record<string, number | null>;
  circuit_open: boolean;
};

export type LlmSettings = {
  provider: string;
  model: string;
  endpoint: string | null;
  max_tokens: number;
  timeout_seconds: number;
  max_retries: number;
  has_secret: boolean;
};

export type LlmModel = { model: string; version: number; currency: string; unit_price_in: string; unit_price_out: string };

export type LlmBudget = {
  period: string;
  limit_tokens: number | null;
  limit_amount: string | null;
  currency: string | null;
  hard_stop: boolean;
  used_tokens: number;
  reserved_tokens: number;
  used_amount: string;
  reserved_amount: string;
};

export type LlmRun = {
  id: string;
  campaign_id: string | null;
  agent: string;
  model: string;
  status: string;
  error_code: string | null;
  tokens_in: number;
  tokens_out: number;
  cost_estimate: string;
  cost_actual: string | null;
  currency: string | null;
  latency_ms: number | null;
  attempts: number;
  created_at: string;
};

export type LlmUsage = { agent: string; runs: number; ok: number; tokens: number; cost_estimate: string };

type Session = { token: string; tenantId?: string };

export const newKey = (): string => crypto.randomUUID();

async function request<T>(method: string, path: string, session: Session | null, body?: unknown, idempotencyKey?: string): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (idempotencyKey) headers["Idempotency-Key"] = idempotencyKey;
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
  devLogin: () => request<{ access_token: string; expires_in: number }>("POST", "/v1/dev/login", null),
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

export const campaigns = {
  intake: (s: Session, body: IntakeInput) => request<IntakeProposal>("POST", "/v1/campaigns/intake", s, body),
  list: (s: Session) => request<Campaign[]>("GET", "/v1/campaigns", s),
  get: (s: Session, id: string) => request<CampaignDetail>("GET", `/v1/campaigns/${id}`, s),
  create: (s: Session, body: CampaignInput) => request<CampaignDetail>("POST", "/v1/campaigns", s, body, newKey()),
  update: (s: Session, id: string, body: CampaignInput, expected: number) =>
    request<CampaignDetail>("PATCH", `/v1/campaigns/${id}`, s, { ...body, expected_version: expected }),
  command: (s: Session, id: string, command: string, expected: number, feedback?: string) =>
    request<{ replay: boolean; campaign: CampaignDetail }>(
      "POST",
      `/v1/campaigns/${id}/commands`,
      s,
      feedback ? { command, expected_version: expected, feedback } : { command, expected_version: expected },
      newKey(),
    ),
  artifacts: (s: Session, id: string) => request<{ campaign_id: string; auto_publish: boolean; artifacts: Artifact[] }>("GET", `/v1/campaigns/${id}/artifacts`, s),
  editStrategy: (s: Session, id: string, body: StrategyPlan, expected: number, base: number) =>
    saveStrategy(`/v1/campaigns/${id}/strategy`, s, { expected_version: expected, base_version_no: base, body }),
  newContentVersion: (s: Session, id: string, body: ContentBundle, latest: number) =>
    request<{ campaign_id: string; artifacts: Artifact[] }>("POST", `/v1/campaigns/${id}/content-versions`, s, { latest_version_no: latest, body }),
  contentVersionAction: (s: Session, id: string, artifact: string, action: "verify" | "submit" | "approve" | "activate") =>
    request<{ campaign_id: string; artifacts: Artifact[] }>("POST", `/v1/campaigns/${id}/content-versions/${artifact}/${action}`, s),
  weeklyPlan: (s: Session, id: string, count: number) =>
    request<{ treatment: "tu" | "usted"; draft: boolean; sheets: ShootSheet[] }>("GET", `/v1/campaigns/${id}/weekly-plan?count=${count}`, s),
  reelHooks: (s: Session, id: string) =>
    request<{ treatment: "tu" | "usted"; options: ReelHookOption[] }>("GET", `/v1/campaigns/${id}/reel-hooks`, s),
  selectPieces: (s: Session, id: string, pieceIds: string[], expected: number) =>
    request<{ campaign_id: string; artifacts: Artifact[] }>("POST", `/v1/campaigns/${id}/content/select-pieces`, s, { expected_version: expected, piece_ids: pieceIds }),
  editContent: (s: Session, id: string, body: ContentBundle, expected: number) =>
    request<{ campaign_id: string; artifacts: Artifact[] }>("PUT", `/v1/campaigns/${id}/content`, s, { expected_version: expected, body }),
};

export type PackagePiece = {
  ref: string; channel: string; format: string; headline: string | null; subject: string | null; body: string; cta: string; hashtags: string[];
  script: Record<string, unknown>[]; image_format: string | null; slide_count: number; schedulable: boolean; suggested_at: string; render_id: string | null; produced: boolean;
  publication: { id: string; status: string; mode: "DEMO" | "SIMULADOR" | "REAL"; scheduled_at: string } | null;
};
export type CampaignPackage = {
  campaign_id: string; name: string; state: string; row_version: number; last_error_code: string | null; resume_at: string | null;
  can_approve: boolean; can_produce: boolean; needs_revalidation: boolean; simulated: boolean; kit_id: string | null;
  strategy: StrategyPlan | null; pieces: PackagePiece[];
};
export type Readiness = { profile: boolean; offers: number; brand_kit: boolean; ai: "real" | "simulada" | "sin_configurar"; budget: boolean };
/** Campaña en un paso: una petición la prepara entera y una persona la revisa y aprueba de una vez. */
export const packages = {
  readiness: (s: Session) => request<Readiness>("GET", "/v1/packages/readiness", s),
  prepare: (s: Session, body: CampaignInput & { event_date: string | null }, key: string) => request<CampaignDetail>("POST", "/v1/packages", s, body, key),
  get: (s: Session, id: string) => request<CampaignPackage>("GET", `/v1/packages/${id}`, s),
  preview: (s: Session, id: string, ref: string, slide = 1) => requestBlob(`/v1/packages/${id}/pieces/${ref}/preview?slide=${slide}`, s),
  produce: (s: Session, id: string, ref: string, kit_id: string, scheduled_at: string) =>
    request<{ render_id: string; publication_id: string | null }>("POST", `/v1/packages/${id}/pieces/${ref}/produce`, s, { kit_id, scheduled_at }),
};

export type ClaimProblem = { ruta?: string; categoria?: string; termino?: string; cifra?: string };

/** Como `request`, pero conserva el detalle del verificador cuando bloquea una edición. */
async function saveStrategy(path: string, session: Session, body: unknown): Promise<{ blocked: { problems: string[]; findings: ClaimProblem[] } | null }> {
  const headers: Record<string, string> = { Authorization: `Bearer ${session.token}`, "Content-Type": "application/json" };
  if (session.tenantId) headers["X-Tenant-Id"] = session.tenantId;
  let response: Response;
  try {
    response = await fetch(`/api${path}`, { method: "PUT", headers, body: JSON.stringify(body) });
  } catch {
    throw new ApiError(0, "network");
  }
  if (response.ok) return { blocked: null };
  const data = (await response.json().catch(() => null)) as { detail?: { code?: string; problems?: string[]; findings?: ClaimProblem[] } } | null;
  if (data?.detail?.code === "strategy_blocked") return { blocked: { problems: data.detail.problems ?? [], findings: data.detail.findings ?? [] } };
  throw new ApiError(response.status, data?.detail?.code ?? "unknown");
}

export const llm = {
  providers: (s: Session) => request<ProviderStatus[]>("GET", "/v1/llm/providers", s),
  settings: (s: Session) => request<LlmSettings | null>("GET", "/v1/llm/settings", s),
  putSettings: (s: Session, body: Omit<LlmSettings, "has_secret"> & { secret_ref?: string | null }) =>
    request<LlmSettings>("PUT", "/v1/llm/settings", s, body),
  models: (s: Session) => request<LlmModel[]>("GET", "/v1/llm/models", s),
  budget: (s: Session) => request<LlmBudget | null>("GET", "/v1/llm/budget", s),
  putBudget: (s: Session, body: { limit_tokens: number | null; limit_amount: string | null; currency: string | null; hard_stop: boolean }) =>
    request<LlmBudget>("PUT", "/v1/llm/budget", s, body),
  runs: (s: Session) => request<LlmRun[]>("GET", "/v1/llm/runs", s),
  usage: (s: Session) => request<LlmUsage[]>("GET", "/v1/llm/usage", s),
  probe: (s: Session) => request<{ run_id: string; status: string }>("POST", "/v1/llm/probe", s, undefined, newKey()),
};

const MESSAGES: Record<string, string> = {
  campaign_not_found: "La campaña no existe o no tienes acceso.",
  stale_version: "La campaña cambió mientras la mirabas. Recarga y vuelve a intentarlo.",
  invalid_transition: "Esa acción no está permitida en el estado actual.",
  revalidation_required: "Una fuente de la base de conocimiento fue revocada, venció o fue sustituida: hay que revalidar antes de aprobar.",
  kb_required: "No hay información aprobada y vigente en la base de conocimiento para usar.",
  retry_not_allowed: "Ya no se puede reintentar.",
  brief_frozen: "El brief ya no se puede editar.",
  idempotency_conflict: "Esa clave de idempotencia ya se usó para otra acción.",
  feedback_required: "Escribe el comentario de cambios.",
  budget_exceeded: "Presupuesto de IA agotado.",
  budget_not_configured: "No hay presupuesto de IA configurado para este mes.",
  llm_not_configured: "La configuración de IA de la empresa está incompleta.",
  model_without_price: "El modelo elegido no tiene tarifa cargada.",
  model_not_allowed: "El modelo no está en la lista permitida.",
  llm_timeout: "La ejecución de IA superó el tiempo máximo.",
  llm_error: "La ejecución de IA falló.",
  run_in_progress: "Ya hay una ejecución en curso con esa clave.",
  entry_not_found: "El registro no existe o no tienes acceso.",
  evidence_required: "Falta evidencia verificable (documento, URL con fecha y huella, o declaración firmada con responsable).",
  validity_required: "Falta la vigencia: fecha de inicio y, en precios o fechas, fin de vigencia y fecha de revisión.",
  author_cannot_approve: "No puedes aprobar contenido que creaste, editaste o enviaste: lo debe aprobar otra persona.",
  content_not_selectable: "Solo se pueden elegir piezas mientras el contenido está en revisión.",
  invalid_selection: "Elija al menos una pieza del paquete.",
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
  claims_blocked: "El verificador volvió a revisar el contenido al aprobar y encontró afirmaciones sin respaldo vigente. No se aprobó.",
  claims_not_verified: "El contenido no tiene una verificación de afirmaciones válida.",
  no_strategy_artifact: "No hay una estrategia generada para aprobar.",
  content_versions_unavailable: "Las versiones nuevas solo se crean en campañas con contenido aprobado.",
  version_not_found: "Esa versión no existe.",
  version_not_draft: "Solo un borrador que no se haya enviado puede enviarse a aprobación.",
  version_not_submitted: "Primero hay que enviar la versión a aprobación.",
  version_not_approved: "Solo una versión aprobada puede usarse para producir.",
  photo_license_not_commercial: "Solo se importan fotos cuya licencia permita uso comercial.",
  photo_has_watermark: "No se importan fotos con marcas de agua.",
  photo_low_resolution: "Resolución insuficiente: el lado menor debe tener al menos 1080 px.",
  photo_source_url_mismatch: "El enlace debe ser https y del mismo banco que el origen elegido.",
  photo_author_required: "Indica el autor de la foto del banco.",
  photo_too_similar: "Ya hay una imagen casi igual en la biblioteca.",
  photo_blocked: "Esa imagen fue rechazada o se retiró su aprobación: no puede usarse.",
  photo_wrong_status: "Solo se rechaza una imagen pendiente y solo se retira una aprobada.",
  photo_already_blocked: "Esa imagen ya estaba rechazada o retirada.",
  photo_repeated: "No repitas la misma foto dentro de una pieza.",
  extra_photos_not_available: "Las fotos adicionales requieren «Dirección de arte» y una foto principal.",
  design_not_available: "Esa composición no está disponible para este formato o plantilla.",
  check_not_available: "El control de calidad automático no está disponible para esta plantilla antigua.",
  focal_not_available: "El punto focal requiere «Dirección de arte» y una foto.",
  batch_items_repeated: "El lote no puede repetir la misma pieza y variante.",
  voice_not_installed: "Esa voz no está instalada en este servidor.",
  voice_timeout: "La voz tardó demasiado; inténtalo de nuevo.",
  voice_failed: "No se pudo generar la voz.",
  voice_needs_motion_template: "La voz requiere una plantilla con movimiento (Dirección de arte).",
  reel_discarded: "Ese reel está descartado: no se puede aprobar ni publicar.",
  script_scene_count: "El guion debe tener un bloque por lámina.",
  script_needs_voice: "El guion necesita una voz.",
  script_not_verified: "El guion contiene algo que la información autorizada no respalda.",
  feed_url_invalid: "La dirección debe ser https, pública y sin credenciales.",
  feed_host_not_public: "Esa dirección no es pública: no se consulta.",
  feed_host_not_found: "No se encontró ese sitio.",
  feed_exists: "Esa fuente ya está registrada.",
  feed_limit: "Se alcanzó el máximo de fuentes.",
  opportunity_not_found: "Esa oportunidad ya no está disponible.",
  contact_conflict: "Ya existe un contacto con ese teléfono o correo.",
  contact_duplicate: "Otro contacto ya usa ese teléfono o correo.",
  contact_not_found: "Ese contacto no existe.",
  opportunity_closed: "La oportunidad ya está cerrada.",
  lost_reason_required: "Indica el motivo de pérdida.",
  quote_price_differs_from_catalogue: "El precio no coincide con el catálogo autorizado.",
  quote_item_without_price: "Ese producto no tiene precio autorizado en esa moneda.",
  quote_item_not_authorised: "Ese producto no está autorizado en la base de conocimiento.",
  quote_outlives_price: "La cotización vencería después que el precio autorizado. Acorta la vigencia.",
  quote_manual_item_incomplete: "Cada concepto manual necesita descripción y precio.",
  quote_validity_out_of_range: "La vigencia debe estar entre hoy y un año.",
  quote_needs_another_approver: "La aprueba otra persona con rol de aprobación (cuatro ojos).",
  quote_invalid_transition: "La cotización ya no está en ese estado.",
  quote_not_approved: "Primero debe aprobarse internamente.",
  quote_not_sent: "Solo se registra la respuesta de cotizaciones enviadas.",
  quote_not_replaceable: "Esa versión ya no se puede reemplazar.",
  quote_expired: "La cotización está vencida: crea una nueva versión.",
  appointment_overlap: "Ya tienes una cita en ese horario.",
  appointment_in_past: "La cita no puede empezar en el pasado.",
  appointment_range_invalid: "Revisa la hora de fin (máximo 8 horas).",
  appointment_outcome_required: "Indica el resultado.",
  appointment_closed: "Esa cita ya está cerrada.",
  job_not_cancellable: "Ese trabajo ya empezó o terminó; no se puede cancelar.",
  job_not_found: "No se encontró el trabajo.",
  connection_required: "Elige la cuenta conectada para ese canal.",
  reel_not_approved: "El reel debe estar aprobado, no descartado y ser de esta pieza.",
  reel_channel_not_supported: "Los reels solo se publican en Instagram y Facebook.",
  connection_mismatch: "Esa cuenta no corresponde al canal o al modo elegido.",
  real_publishing_disabled: "La publicación real está desactivada en el servidor.",
  confirmation_needs_another_person: "La confirma otra persona con rol de aprobación.",
  confirmation_only_for_real: "Solo las publicaciones reales necesitan confirmación.",
  oauth_not_configured: "Falta configurar la app de la plataforma en el servidor (ver la lista de requisitos).",
  connection_not_found: "No se encontró la conexión.",
  import_empty: "El archivo no tiene filas con datos.",
  import_too_many_rows: "Máximo 1000 filas por importación.",
  followup_needs_date: "El seguimiento necesita fecha.",
  followup_not_pending: "Ese seguimiento ya estaba hecho.",
  conversation_without_messages: "La conversación todavía no tiene mensajes del cliente.",
  value_needs_currency: "El valor necesita moneda.",
  whatsapp_number_taken: "Ese número ya está conectado a otra empresa.",
  whatsapp_account_missing: "Primero guarda el número de WhatsApp (Phone Number ID).",
  whatsapp_not_configured: "Falta configurar WhatsApp en el servidor.",
  conversation_not_open: "La conversación no está abierta.",
  voice_not_found: "Esa voz no existe.",
  template_without_motion: "La plantilla «Dirección de arte» todavía no tiene versión animada.",
  no_layout_for_format: "El director de arte no tiene una composición de este formato para esta pieza.",
  template_without_slides: "Un carrusel con láminas narrativas requiere la plantilla «Campaña con imagen».",
  content_not_editable: "Solo se puede corregir el contenido cuando está bloqueado.",
  invalid_content: "El contenido corregido no es válido: revisa canales, asuntos de correo, fuentes y el guion del reel (6 a 10 escenas, gancho de hasta 8 palabras, texto en pantalla de hasta 6 y llamada final).",
  provider_not_enabled: "Ese proveedor no está habilitado: falta confirmar su nivel gratuito o su clave en el servidor.",
  fixed_provider_endpoint: "Los proveedores reales usan su dirección oficial y la clave del servidor.",
  provider_rate_limited: "El proveedor de IA limitó las solicitudes. Inténtalo más tarde.",
  provider_quota_exhausted: "Se alcanzó la cuota configurada del proveedor de IA.",
  provider_temporarily_disabled: "El proveedor de IA está pausado temporalmente por fallas repetidas.",
  approver_mismatch: "La aprobación no coincide con quien aprueba.",
  artifact_is_immutable: "Un contenido generado no se modifica: se crea una versión nueva.",
};

const CREATIVE_MESSAGES: Record<string, string> = {
  low_contrast: "El contraste entre el texto y el fondo es insuficiente.",
  logo_invalid_png: "El logotipo debe ser un PNG válido.",
  photo_invalid: "La fotografía debe ser un JPG o PNG válido.",
  photo_bad_size: "La fotografía debe medir entre 600 y 6000 px y pesar como máximo 2 MB al optimizarse.",
  photo_not_approved: "La fotografía necesita la aprobación de otra persona.",
  photo_duplicated: "Esa fotografía ya está cargada.",
  logo_too_large: "El logotipo es demasiado grande (máximo 2000 px y 1 MB).",
  brand_kit_changed: "El kit de marca cambió desde que abriste la revisión. Vuelve a abrirla para ver las imágenes nuevas.",
  author_without_access: "Quien pidió la campaña ya no tiene acceso a la empresa.",
  event_date_in_the_past: "La fecha de inicio ya pasó. Escribe una fecha futura.",
  brand_kit_not_approved: "Falta un kit de marca aprobado por otra persona.",
  content_not_approved: "La campaña no tiene contenido aprobado.",
  claims_not_verified: "El contenido ya no supera la verificación de afirmaciones.",
  content_changed: "El contenido cambió desde que se generó la pieza.",
  not_enough_text_for_carousel: "El carrusel necesita titular y al menos tres frases en el texto aprobado.",
  text_does_not_fit: "El texto aprobado no cabe en este formato sin recortarlo.",
  subtitle_does_not_fit: "El texto no cabe en los subtítulos del reel.",
  source_not_approved: "El carrusel debe estar aprobado antes de crear el reel.",
  invalid_schedule_time: "Elige una fecha desde ahora y hasta dentro de un año.",
  publication_not_pending: "La publicación ya no está pendiente.",
  schedule_conflict: "No se pudo programar. Actualiza el calendario e inténtalo de nuevo.",
  render_not_approved: "La pieza necesita la aprobación de otra persona.",
  invalid_strategy: "Hay campos vacíos o demasiado largos en la estrategia.",
  strategy_not_editable: "La estrategia solo se puede editar mientras está en revisión.",
  angle_required: "Elija uno de los tres ángulos de la campaña antes de aprobar la estrategia.",
  images_not_configured: "Cloudflare no está configurado en el servidor.",
  free_plan_not_confirmed: "Falta confirmar que la cuenta usa el plan gratuito.",
  image_daily_limit: "Se alcanzó el límite diario de imágenes.",
  daily_quota_exhausted: "Cloudflare indica que la cuota gratuita de hoy está agotada.",
  invalid_credentials: "Cloudflare no aceptó las credenciales.",
  paid_plan_required: "El modelo exigiría un plan de pago: no se genera.",
  provider_busy: "Cloudflare no tiene capacidad ahora. Inténtalo más tarde.",
  provider_rate_limited: "Cloudflare limitó las solicitudes. Espera un momento.",
  provider_error: "Cloudflare no pudo generar la imagen.",
  provider_image_invalid: "La imagen recibida no es válida.",
  duplicated_image: "Esa imagen ya existe.",
  renderer_busy: "Hay otra generación en curso. Espera a que termine.",
  html_renderer_not_built: "El exportador de plantillas no está disponible.",
  render_failed: "No se pudo generar la pieza. Inténtalo de nuevo.",
  piece_too_large: "La pieza pesa demasiado. Prueba otra fotografía.",
  insufficient_memory: "No hay memoria suficiente para generar ahora.",
  ffmpeg_not_available: "El generador de video no está disponible.",
  render_timeout: "El video tardó demasiado en generarse.",
  author_cannot_approve: "No puedes aprobar algo que creaste tú.",
  rate_limited: "Demasiadas solicitudes seguidas. Espera un minuto.",
  agent_busy: "Hay otras generaciones en curso. Espera unos segundos.",
};

export function describeError(error: unknown): string {
  const creativeMessage = error instanceof ApiError ? CREATIVE_MESSAGES[error.code] : undefined;
  if (creativeMessage) return creativeMessage;
  if (error instanceof ApiError) return MESSAGES[error.code] ?? "Ocurrió un error inesperado.";
  return "Ocurrió un error inesperado.";
}

// ------------------------------------------------------------------ Agentes (bloque 1)
export type RunMode = "LIVE" | "DEMO";
export type AgentRun = {
  id: string; agent: string; mode: RunMode; provider: string; model: string | null; status: string;
  error_code: string | null; subject_type: string; subject_id: string | null; llm_calls: number;
  tool_calls: number; retries: number; tokens_in: number; tokens_out: number; latency_ms: number;
  started_at: string; finished_at: string | null;
};
export type AgentStep = {
  seq: number; kind: string; name: string; status: string; latency_ms: number; tokens_in: number;
  tokens_out: number; detail: Record<string, unknown>; created_at: string;
};
export type ToolCallRow = { tool: string; effect: string; outcome: string; arguments: Record<string, unknown>; latency_ms: number; created_at: string };
export type RunDetail = AgentRun & { steps: AgentStep[]; tool_call_log: ToolCallRow[] };
export type SandboxMessage = { id: string; role: string; body: string; run_id: string | null; created_at: string; mode: RunMode | null; run_status: string | null };
export type Conversation = {
  id: string; contact_name: string; status: string; handoff_reason: string | null; synthetic: boolean;
  created_at: string; updated_at: string;
};
export type ConversationDetail = Conversation & {
  messages: SandboxMessage[];
  runs: { id: string; mode: RunMode; status: string; error_code: string | null; started_at: string }[];
  last_run?: { id: string; status: string; error_code: string | null };
};
export type ResearchSource = {
  id: string; title: string; competitor: string | null; source_kind: string; reference: string | null;
  provenance: string; synthetic: boolean; created_at: string; excerpt: string; length: number;
};
export type ResearchFinding = { statement: string; source_id: string; evidence: string };
export type ResearchReport = {
  id: string; title: string; status: string; created_at: string; run_id: string; mode: RunMode; source_ids: string[];
  body: {
    summary: string; competitors: { name: string; value_propositions: ResearchFinding[]; messages: ResearchFinding[] }[];
    opportunities: { statement: string; rationale: string; source_ids: string[]; kb_version_ids: string[] }[];
    missing_information: string[]; validation: { problems: string[] }; synthetic_sources: boolean;
  };
};
export type ReportSummary = { id: string; title: string; status: string; created_at: string; run_id: string; mode: RunMode; sources: number; synthetic: boolean };

export const agents = {
  conversations: (s: Session) => request<Conversation[]>("GET", "/v1/agents/conversations", s),
  createConversation: (s: Session, contact_name: string) => request<ConversationDetail>("POST", "/v1/agents/conversations", s, { contact_name }),
  conversation: (s: Session, id: string) => request<ConversationDetail>("GET", `/v1/agents/conversations/${id}`, s),
  say: (s: Session, id: string, body: string) =>
    request<ConversationDetail>("POST", `/v1/agents/conversations/${id}/messages`, s, { body, client_message_id: newKey() }),
  operator: (s: Session, id: string, body: string, reopen: boolean) =>
    request<ConversationDetail>("POST", `/v1/agents/conversations/${id}/operator`, s, { body, reopen }),
  sources: (s: Session) => request<ResearchSource[]>("GET", "/v1/agents/research/sources", s),
  createSource: (s: Session, body: { title: string; competitor: string | null; source_kind: string; reference: string | null; provenance: string; content: string; synthetic: boolean }) =>
    request<{ id: string }>("POST", "/v1/agents/research/sources", s, body),
  reports: (s: Session) => request<ReportSummary[]>("GET", "/v1/agents/research/reports", s),
  report: (s: Session, id: string) => request<ResearchReport>("GET", `/v1/agents/research/reports/${id}`, s),
  createReport: (s: Session, title: string, source_ids: string[]) =>
    request<ResearchReport & { error_code?: string }>("POST", "/v1/agents/research/reports", s, { title, source_ids }),
  runs: (s: Session) => request<AgentRun[]>("GET", "/v1/agents/runs", s),
  run: (s: Session, id: string) => request<RunDetail>("GET", `/v1/agents/runs/${id}`, s),
};

// ------------------------------------------------------------------ Estudio creativo
export type BrandKit = {
  id: string; version_no: number; status: string; brand_name: string; background: string; text_color: string;
  accent: string; font: string; has_logo: boolean; created_by: string;
};
export type BrandPhoto = {
  id: string; title: string; provenance: string; status: string; created_by: string; created_at: string; width: number; height: number;
  approved_by?: string | null; approved_at?: string | null; blocked_by?: string | null; blocked_at?: string | null; blocked_reason?: string | null;
  source?: string | null; author?: string | null; source_url?: string | null; license_name?: string | null; license_terms?: string | null;
  topic?: string | null; sector?: string | null; style?: string | null; campaign_id?: string | null; used_in?: number; ai_generated?: boolean; usable?: boolean;
};
export type PhotoBody = {
  title: string; provenance: string; rights_confirmed: true; image_base64: string;
  details?: { source: string; author: string; source_url: string; license_name: string; license_terms: string; commercial_use: boolean;
    no_watermark: boolean; topic: string; sector: string; style: string; campaign_id: string | null };
};
export type RenderBody = {
  campaign_id: string; piece_ref: string; format: string; template: string; photo_id: string | null;
  design?: string; mirror?: boolean; extra_photo_ids?: string[]; focal_x?: number | null; focal_y?: number | null;
};
export type Proposal = { key: string; name: string; image: string; without_photo: string; mirrorable: boolean; recommended: boolean };
export type QualityReport = { findings: { slide: number; code: string; detail: string }[]; human_review: string[] };
export type PhotoSuggestion = { id: string; score: number; shared_words: string[]; already_used: boolean };
export type BrandKitInput = Pick<BrandKit, "brand_name" | "background" | "text_color" | "accent" | "font"> & { logo_png_base64: string | null };
export type CreativePiece = {
  id: string; render_id: string; format: string; template: string; piece_ref: string; slide_no: number;
  width: number; height: number; status: string; created_by: string; created_at: string;
};
export type Reel = {
  id: string; source_render_id: string; duration_ms: number; status: string; created_by: string; engine_version: number; current_engine: boolean;
  has_audio?: boolean; voice_key?: string; discarded_reason?: string | null;
  narration?: { voice?: string; speed?: number; trimmed?: boolean; licence?: string; scenes?: { seconds: number; lines: { text: string; caption: boolean; start: number; seconds: number }[] }[] };
};
export type VoiceCatalog = {
  engine: string; min_speed: number; max_speed: number;
  voices: { id: string; label: string; locale: string; quality: string; licence: string; licence_url: string; engine: string; engine_detail: string; installed: boolean; default: boolean }[];
};

async function requestBlob(path: string, session: Session): Promise<Blob> {
  const headers: Record<string, string> = { Authorization: `Bearer ${session.token}` };
  if (session.tenantId) headers["X-Tenant-Id"] = session.tenantId;
  let response: Response;
  try {
    response = await fetch(`/api${path}`, { headers });
  } catch {
    throw new ApiError(0, "network");
  }
  if (!response.ok) throw new ApiError(response.status, "unknown");
  return response.blob();
}

/** Vista previa: una lámina PNG sin guardar, con el número total de láminas. */
async function requestPreview(path: string, session: Session, body: unknown): Promise<{ blob: Blob; slides: number }> {
  const headers: Record<string, string> = { Authorization: `Bearer ${session.token}`, "Content-Type": "application/json" };
  if (session.tenantId) headers["X-Tenant-Id"] = session.tenantId;
  let response: Response;
  try {
    response = await fetch(`/api${path}`, { method: "POST", headers, body: JSON.stringify(body) });
  } catch {
    throw new ApiError(0, "network");
  }
  if (!response.ok) {
    const data = (await response.json().catch(() => null)) as { detail?: { code?: string } } | null;
    throw new ApiError(response.status, data?.detail?.code ?? "unknown");
  }
  return { blob: await response.blob(), slides: Number(response.headers.get("X-Slide-Count") ?? 1) };
}

export type Publication = {
  id: string; campaign_id: string; campaign_name: string; render_id: string; piece_ref: string; channel: "instagram" | "facebook" | "linkedin";
  mode: "DEMO" | "SIMULADOR" | "REAL"; status: "programada" | "enviando" | "publicada" | "cancelada" | "fallida" | "revisar"; scheduled_at: string; attempts: number;
  last_error: string | null; external_ref: string | null; published_at: string | null; scheduled_by: string;
  connection_id: string | null; confirmed_by: string | null; account_name: string | null; reel_id?: string | null;
};
export type Schedulable = { render_id: string; campaign_id: string; campaign_name: string; piece_ref: string; format: string; template: string; slides: number };
export type CalendarData = { items: Publication[]; schedulable: Schedulable[]; paused: boolean; worker_running: boolean; modes: ("DEMO" | "SIMULADOR" | "REAL")[]; reels?: { id: string; source_render_id: string; campaign_name: string; duration_ms: number; has_audio: boolean }[] };
export type PublicationEvent = { id: number; event: string; detail: string | null; actor_user_id: string | null; at: string };
export const publications = {
  calendar: (s: Session) => request<CalendarData>("GET", "/v1/publications", s),
  events: (s: Session, id: string) => request<PublicationEvent[]>("GET", `/v1/publications/${id}/events`, s),
  schedule: (s: Session, body: { render_id: string; channel: string; scheduled_at: string; mode?: string; connection_id?: string | null; reel_id?: string | null }) =>
    request<{ id: string; replayed: boolean }>("POST", "/v1/publications", s, body),
  cancel: (s: Session, id: string) => request<unknown>("POST", `/v1/publications/${id}/cancel`, s),
  reschedule: (s: Session, id: string, scheduled_at: string) => request<unknown>("POST", `/v1/publications/${id}/reschedule`, s, { scheduled_at }),
  pause: (s: Session, paused: boolean) => request<unknown>("PUT", "/v1/publications/pause", s, { paused }),
  confirm: (s: Session, id: string) => request<unknown>("POST", `/v1/publications/${id}/confirm`, s),
};

export type SocialConnection = { id: string; provider: "meta" | "linkedin"; kind: "facebook_page" | "instagram" | "linkedin_member" | "linkedin_organization"; external_id: string; display_name: string; mode: "simulador" | "real"; status: string; token_expires_at: string | null };
export type SocialState = { connections: SocialConnection[]; real_publishing_enabled: boolean; oauth_missing: Record<string, string[]> };
export const socialApi = {
  state: (s: Session) => request<SocialState>("GET", "/v1/social/connections", s),
  simulate: (s: Session, provider: string) => request<{ created: number }>("POST", "/v1/social/connections/simulated", s, { provider, organization: true }),
  start: (s: Session, provider: string, organization: boolean) => request<{ authorize_url: string }>("GET", `/v1/social/oauth/${provider}/start?organization=${organization}`, s),
  revoke: (s: Session, id: string) => request<unknown>("POST", `/v1/social/connections/${id}/revoke`, s),
};

export type AiGeneration = {
  id: string; campaign_id: string; piece_ref: string; variant: "a" | "b"; status: "iniciada" | "ok" | "error"; error_code: string | null;
  photo_id: string | null; photo_status: string | null; created_by: string;
};
export type AiImages = { problem: string | null; model: string; used_today: number; daily_limit: number; generations: AiGeneration[] };

export const creative = {
  aiImages: (s: Session) => request<AiImages>("GET", "/v1/creative/images", s),
  checkImages: (s: Session) => request<unknown>("POST", "/v1/creative/images/check", s),
  generateImage: (s: Session, body: { campaign_id: string; piece_ref: string; variant: "a" | "b"; rights_confirmed: true }) =>
    request<unknown>("POST", "/v1/creative/images", s, body),
  kits: (s: Session) => request<BrandKit[]>("GET", "/v1/creative/brand-kits", s),
  createKit: (s: Session, body: BrandKitInput) => request<BrandKit>("POST", "/v1/creative/brand-kits", s, body),
  approveKit: (s: Session, id: string) => request<unknown>("POST", `/v1/creative/brand-kits/${id}/approve`, s),
  pieces: (s: Session, campaign: string) => request<CreativePiece[]>("GET", `/v1/creative/campaigns/${campaign}/pieces`, s),
  imageBatch: (s: Session, body: { campaign_id: string; items: { piece_ref: string; variant: "a" | "b" }[]; rights_confirmed: true }) =>
    request<{ requested: number; results: { piece_ref: string; variant: string; status: string; error?: string }[] }>("POST", "/v1/creative/images/batch", s, body),
  proposals: (s: Session, body: RenderBody) => request<{ proposals: Proposal[] }>("POST", "/v1/creative/renders/proposals", s, body),
  checkPiece: (s: Session, body: RenderBody) => request<QualityReport>("POST", "/v1/creative/renders/check", s, body),
  suggestPhotos: (s: Session, campaign: string, piece: string) =>
    request<PhotoSuggestion[]>("GET", `/v1/creative/campaigns/${campaign}/photo-suggestions?piece_ref=${encodeURIComponent(piece)}`, s),
  blockPhoto: (s: Session, id: string, action: "reject" | "withdraw", reason: string) =>
    request<unknown>("POST", `/v1/creative/photos/${id}/block/${action}`, s, { reason }),
  render: (s: Session, body: RenderBody) =>
    request<{ render_id: string; replayed: boolean; hero_reused_in?: string[] }>("POST", "/v1/creative/renders", s, body),
  artDirection: (s: Session, campaign: string) => request<ArtDirection>("GET", `/v1/creative/campaigns/${campaign}/art-direction`, s),
  previewPiece: (s: Session, body: RenderBody & { slide: number }) =>
    requestPreview("/v1/creative/renders/preview", s, body),
  approveRender: (s: Session, id: string) => request<unknown>("POST", `/v1/creative/renders/${id}/approve`, s),
  reels: (s: Session, campaign: string) => request<Reel[]>("GET", `/v1/creative/campaigns/${campaign}/reels`, s),
  createReel: (s: Session, source_render_id: string, audio: { voice_id: string; speed: number; captions: boolean; script?: string[] | null } | null = null) =>
    request<{ reel_id?: string; job_id?: string; status?: string; replayed: boolean }>("POST", "/v1/creative/reels", s, audio ? { source_render_id, voice: { voice_id: audio.voice_id, speed: audio.speed }, captions: audio.captions, script: audio.script ?? null } : { source_render_id }),
  voices: (s: Session) => request<VoiceCatalog>("GET", "/v1/creative/reels/voices", s),
  voiceSample: (s: Session, id: string, speed: number) => requestPreview(`/v1/creative/reels/voices/${id}/preview?speed=${speed}`, s, {}),
  discardReel: (s: Session, id: string, reason: string) => request<unknown>("POST", `/v1/creative/reels/${id}/discard`, s, { reason }),
  approveReel: (s: Session, id: string) => request<unknown>("POST", `/v1/creative/reels/${id}/approve`, s),
  photos: (s: Session) => request<BrandPhoto[]>("GET", "/v1/creative/photos", s),
  uploadPhoto: (s: Session, body: PhotoBody) =>
    request<unknown>("POST", "/v1/creative/photos", s, body),
  approvePhoto: (s: Session, id: string) => request<unknown>("POST", `/v1/creative/photos/${id}/approve`, s),
  photoFile: (s: Session, id: string) => requestBlob(`/v1/creative/photos/${id}/download`, s),
  pieceFile: (s: Session, id: string) => requestBlob(`/v1/creative/pieces/${id}/download`, s),
  renderZip: (s: Session, id: string) => requestBlob(`/v1/creative/renders/${id}/zip`, s),
  reelFile: (s: Session, id: string) => requestBlob(`/v1/creative/reels/${id}/download`, s),
};

export type TrendFeed = { id: string; title: string; url: string; active: boolean; every_hours: number; last_status: string | null; last_new: number | null; last_at: string | null; items: number };
export type Opportunity = {
  key: string; topic: string; signal: string; confidence: string; relevance: string; relevance_detail: { level: string; score: number; points: { points: number; reason: string }[] }; items: number; domains: string[]; services: string[];
  justification: string; hook: string; formats: string[]; channels: string[];
  evidence: { title: string; url: string; summary: string; published_at: string; fetched_at: string; source: string }[];
};
export type Critique = {
  remarks: { reader: string; piece: string; detail: string }[];
  pieces: { id: string; channel: string; hooks: { text: string; score: number; reason: string; source: string }[]; reel_script: string[]; caption_lint: { channel: string; status: string; visible: string; visible_chars: number; length: number; findings: { level: string; rule: string; detail: string }[] } | null }[];
};
export const trends = {
  feeds: (s: Session) => request<TrendFeed[]>("GET", "/v1/trends/feeds", s),
  addFeed: (s: Session, title: string, url: string, every_hours: number) => request<{ id: string }>("POST", "/v1/trends/feeds", s, { title, url, every_hours }),
  updateFeed: (s: Session, id: string, active: boolean, every_hours: number) => request<unknown>("POST", `/v1/trends/feeds/${id}`, s, { active, every_hours }),
  refresh: (s: Session) => request<{ checked: number; results: { feed: string; status: string; new_items: number }[] }>("POST", "/v1/trends/refresh", s),
  opportunities: (s: Session) => request<Opportunity[]>("GET", "/v1/trends/opportunities", s),
  draft: (s: Session, key: string) => request<{ campaign_id: string; replayed: boolean }>("POST", "/v1/trends/drafts", s, { key }),
  critique: (s: Session, campaign: string) => request<Critique>("GET", `/v1/trends/campaigns/${campaign}/critique`, s),
};

export type Assessment = { score: number; level: string; intents: string[]; points: { points: number; reason: string }[]; next_step: string; objections?: [string, string, string][] };
export type CrmOpportunity = {
  id: string; contact_id: string; title: string; stage: string; offer: string; value_amount: string | null; value_currency: string | null;
  lost_reason: string | null; synthetic: boolean; created_at: string; updated_at: string; contact_name?: string; assessment: Assessment;
};
export type CrmContact = {
  id: string; name: string; email: string | null; phone: string | null; organization: string; source: string; consent: string; synthetic: boolean;
  opportunities: CrmOpportunity[];
  activities: { id: string; opportunity_id: string | null; kind: string; body: string; due_at: string | null; created_at: string }[];
  pending_followups: { id: string; body: string; due_at: string; opportunity_id: string | null }[];
  conversation: { role: string; body: string; created_at: string }[];
};
export type CrmPipeline = {
  stages: string[]; opportunities: (CrmOpportunity & { contact_name: string })[];
  totals: Record<string, { count: number; value: Record<string, string> }>;
  followups: { id: string; contact_id: string; contact_name: string; body: string; due_at: string }[];
};
export const crm = {
  pipeline: (s: Session) => request<CrmPipeline>("GET", "/v1/crm/pipeline", s),
  contact: (s: Session, id: string) => request<CrmContact>("GET", `/v1/crm/contacts/${id}`, s),
  createContact: (s: Session, body: { name: string; email: string | null; phone: string | null; organization: string; consent: "desconocido" | "otorgado" | "rechazado" }) =>
    request<{ id: string; duplicate: boolean }>("POST", "/v1/crm/contacts", s, body),
  createOpportunity: (s: Session, body: { contact_id: string; title: string }) => request<{ id: string; duplicate: boolean }>("POST", "/v1/crm/opportunities", s, body),
  stage: (s: Session, id: string, stage: string, lost_reason: string | null) => request<unknown>("POST", `/v1/crm/opportunities/${id}/stage`, s, { stage, lost_reason }),
  addActivity: (s: Session, body: { contact_id: string; opportunity_id: string | null; kind: string; body: string; due_at?: string | null; ref_id?: string }) =>
    request<{ id: string }>("POST", "/v1/crm/activities", s, body),
  fromConversation: (s: Session, id: string) => request<{ contact_id: string; opportunity_id: string; replayed: boolean }>("POST", `/v1/crm/from-conversation/${id}`, s),
};

export type WaStatus = {
  server_configured: boolean; webhook_path: string; sending: string;
  account: { phone_number_id: string; display_phone: string; mode: string; active: boolean; updated_at: string } | null;
};
export type WaInbox = {
  id: string; contact_name: string; wa_id: string; status: string; handoff_reason: string | null; synthetic: boolean;
  last_inbound_at: string | null; updated_at: string; last_message: string | null; contact_id: string | null; intents: string[]; window_open: boolean;
};
export const whatsapp = {
  status: (s: Session) => request<WaStatus>("GET", "/v1/whatsapp/status", s),
  saveAccount: (s: Session, phone_number_id: string, display_phone: string) => request<unknown>("POST", "/v1/whatsapp/account", s, { phone_number_id, display_phone }),
  simulate: (s: Session, wa_id: string, name: string, body: string) => request<{ received: number; stored: number }>("POST", "/v1/whatsapp/simulate", s, { wa_id, name, body }),
  inbox: (s: Session) => request<WaInbox[]>("GET", "/v1/whatsapp/inbox", s),
  draft: (s: Session, id: string) => request<{ run_id: string; status: string; error_code: string | null }>("POST", `/v1/whatsapp/conversations/${id}/draft`, s),
};

export type Integration = { key: string; name: string; state: string; level: number; evidence: string; missing: string[]; cost: string; external: boolean };
export const integrations = {
  status: (s: Session) => request<Integration[]>("GET", "/v1/integrations", s),
};

export type Ratio = { parte: number; total: number; porcentaje: number | null; muestra_insuficiente: boolean };
export type FunnelSide = {
  oportunidades: number; abiertas: number; alcanzaron: Record<string, number>;
  conversion: ({ de: string; a: string } & Ratio)[]; tasa_cierre: Ratio; motivos_perdida: [string, number][];
};
export type MoneySide = { abierto: Record<string, string>; ganado: Record<string, string>; sin_valor: number; monedas: string[] };
export type Origins<T> = { observado: T; simulado: T };
export type CommercialBoard = {
  ventana_dias: number; leyenda: Record<string, string>; muestra_minima: number;
  embudo: Origins<FunnelSide>; valor_pipeline: Origins<MoneySide>;
  leads: Origins<{ total: number; por_origen: Record<string, number>; por_semana: [string, number][] }>;
  seguimientos: Origins<{ programados: number; pendientes: number; vencidos: number; cumplidos: number; cumplidos_a_tiempo: Ratio }>;
  whatsapp: Origins<{ conversaciones: number; por_canal: Record<string, number>; mensajes_cliente: number; respuestas_agente: number; derivadas_a_persona: number; ventana_24h_abierta: number; registradas_en_crm: Ratio }>;
  campanas: { id: string; nombre: string; estado: string; canales: string[]; produccion: { piezas_aprobadas: number; reels_aprobados: number }; publicaciones_simuladas: { publicadas_demo: number; programadas_demo: number }; publicaciones_reales: number; contactos_observados: number; oportunidades: number; valor: MoneySide }[];
  no_disponible: { metrica: string; motivo: string }[];
};
export const analytics = {
  commercial: (s: Session, days: number) => request<CommercialBoard>("GET", `/v1/analytics/commercial?days=${days}`, s),
  csv: (s: Session) => requestBlob("/v1/analytics/opportunities.csv", s),
};
export type ImportResult = { dry_run: boolean; created: number; summary: Record<string, number>; unknown_columns: string[]; rows: { line: number; status: string; error: string | null; name: string | null }[] };
export const crmImport = (s: Session, csv: string, dry_run: boolean) => request<ImportResult>("POST", "/v1/crm/import", s, { csv, dry_run });

export type CatalogItem = { version_id: string; kind: string; fields: { title?: string; price_amount?: string | null; price_currency?: string | null } };
export type QuoteLineIn = { kb_version_id?: string; description?: string; quantity: string; unit_price?: string };
export type Quote = {
  id: string; code: string; opportunity_id: string; contact_name: string; opportunity_title: string; number: number; version: number;
  status: "borrador" | "aprobada" | "enviada" | "aceptada" | "rechazada" | "reemplazada"; currency: string; total: string; subtotal: string; tax: string;
  tax_rate: string | null; valid_until: string; manual_prices: boolean; synthetic: boolean; created_by: string; expired: boolean;
  items: { description: string; quantity: string; unit_price: string; amount: string; kb_version_id: string | null }[];
};
export type Appointment = { id: string; contact_id: string; contact_name: string; opportunity_id: string | null; title: string; kind: string; starts_at: string; ends_at: string; location: string; notes: string; status: string; outcome: string | null; synthetic: boolean };
export type AgendaData = { appointments: Appointment[]; followups: { id: string; contact_id: string; contact_name: string; opportunity_id: string | null; body: string; due_at: string; overdue: boolean }[]; days: number };
export const sales = {
  catalog: (s: Session) => request<CatalogItem[]>("GET", "/v1/kb/authorized", s),
  quotes: (s: Session, opportunityId?: string) => request<Quote[]>("GET", `/v1/crm/quotes${opportunityId ? `?opportunity_id=${opportunityId}` : ""}`, s),
  createQuote: (s: Session, body: { opportunity_id: string; currency: string; items: QuoteLineIn[]; tax_rate: string | null; valid_until: string | null; notes: string; replaces: string | null }) =>
    request<{ id: string; code: string; version: number; total: string }>("POST", "/v1/crm/quotes", s, body),
  approve: (s: Session, id: string) => request<unknown>("POST", `/v1/crm/quotes/${id}/approve`, s),
  sent: (s: Session, id: string, channel: string, note: string) => request<unknown>("POST", `/v1/crm/quotes/${id}/sent`, s, { channel, note }),
  decision: (s: Session, id: string, accepted: boolean, note: string) => request<unknown>("POST", `/v1/crm/quotes/${id}/decision`, s, { accepted, note }),
  pdf: (s: Session, id: string) => requestBlob(`/v1/crm/quotes/${id}/pdf`, s),
  agenda: (s: Session, days: number) => request<AgendaData>("GET", `/v1/crm/agenda?days=${days}`, s),
  createAppointment: (s: Session, body: { contact_id: string; opportunity_id: string | null; title: string; kind: string; starts_at: string; ends_at: string; location: string; notes: string }) =>
    request<{ id: string }>("POST", "/v1/crm/appointments", s, body),
  appointmentStatus: (s: Session, id: string, status: string, outcome: string | null, follow_up_days: number | null) =>
    request<unknown>("POST", `/v1/crm/appointments/${id}/status`, s, { status, outcome, follow_up_days }),
  ics: (s: Session, id: string) => requestBlob(`/v1/crm/appointments/${id}/ics`, s),
};

export function saveBlob(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

export type ReelJob = { id: string; status: "en_cola" | "procesando" | "completado" | "fallido" | "cancelado"; stage: string; progress: number; attempts: number; error_code: string | null; reel_id: string | null; created_at: string; next_attempt_at: string; voice_id: string | null };
export const reelJobs = {
  list: (s: Session, campaignId: string) => request<ReelJob[]>("GET", `/v1/creative/campaigns/${campaignId}/reel-jobs`, s),
  cancel: (s: Session, id: string) => request<unknown>("POST", `/v1/creative/reel-jobs/${id}/cancel`, s),
};

export const slotsApi = (s: Session, offset: number) => request<{ slots: string[]; minutes: number; busy: number }>("GET", `/v1/crm/agenda/slots?utc_offset_minutes=${offset}`, s);
