// Authorization Code + PKCE (S256) con cliente público. Solo WebCrypto, sin librerías ni SDK propietario.
// El token de acceso vive solo en memoria: recargar la página exige iniciar sesión de nuevo.
import type { AuthConfig } from "./api";

const STATE_KEY = "mp.oidc.pending";
export const CALLBACK_PATH = "/auth/callback";

type Pending = { state: string; verifier: string };

function randomString(bytes: number): string {
  const buffer = new Uint8Array(bytes);
  crypto.getRandomValues(buffer);
  return base64Url(buffer);
}

function base64Url(bytes: Uint8Array): string {
  let binary = "";
  bytes.forEach((b) => (binary += String.fromCharCode(b)));
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export async function challengeFor(verifier: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  return base64Url(new Uint8Array(digest));
}

function redirectUri(): string {
  return `${window.location.origin}${CALLBACK_PATH}`;
}

export async function startLogin(config: AuthConfig): Promise<void> {
  if (!config.enabled || !config.authorization_endpoint || !config.client_id) {
    throw new Error("El inicio de sesión no está habilitado");
  }
  const pending: Pending = { state: randomString(32), verifier: randomString(48) };
  window.sessionStorage.setItem(STATE_KEY, JSON.stringify(pending));
  const url = new URL(config.authorization_endpoint);
  url.search = new URLSearchParams({
    response_type: "code",
    client_id: config.client_id,
    redirect_uri: redirectUri(),
    scope: config.scope ?? "openid profile email",
    state: pending.state,
    code_challenge: await challengeFor(pending.verifier),
    code_challenge_method: "S256",
  }).toString();
  window.location.assign(url.toString());
}

export type CallbackResult =
  | { kind: "none" }
  | { kind: "token"; accessToken: string; expiresAt: number }
  | { kind: "error"; reason: string };

/** Si la URL es la de retorno del proveedor, canjea el código por el token de acceso. */
export async function completeLoginIfCallback(config: AuthConfig): Promise<CallbackResult> {
  if (window.location.pathname !== CALLBACK_PATH) return { kind: "none" };
  const params = new URLSearchParams(window.location.search);
  window.history.replaceState(null, "", "/"); // el código no debe quedar en la URL ni el historial
  const raw = window.sessionStorage.getItem(STATE_KEY);
  window.sessionStorage.removeItem(STATE_KEY);
  if (params.get("error")) return { kind: "error", reason: "El proveedor rechazó el inicio de sesión." };
  const code = params.get("code");
  if (!raw || !code || !config.token_endpoint || !config.client_id) {
    return { kind: "error", reason: "Respuesta de inicio de sesión incompleta." };
  }
  const pending = JSON.parse(raw) as Pending;
  if (params.get("state") !== pending.state) {
    return { kind: "error", reason: "El estado de la sesión no coincide; se canceló por seguridad." };
  }
  let response: Response;
  try {
    response = await fetch(config.token_endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded", Accept: "application/json" },
      body: new URLSearchParams({
        grant_type: "authorization_code",
        code,
        redirect_uri: redirectUri(),
        client_id: config.client_id,
        code_verifier: pending.verifier,
      }),
    });
  } catch {
    return { kind: "error", reason: "No se pudo contactar con el proveedor de identidad." };
  }
  if (!response.ok) return { kind: "error", reason: "El proveedor no aceptó el código de acceso." };
  const body = (await response.json()) as { access_token?: string; expires_in?: number };
  if (!body.access_token) return { kind: "error", reason: "El proveedor no devolvió un token de acceso." };
  const lifetime = typeof body.expires_in === "number" ? body.expires_in : 300;
  return { kind: "token", accessToken: body.access_token, expiresAt: Date.now() + lifetime * 1000 };
}
