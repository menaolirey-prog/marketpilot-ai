import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ApiError, api, type AuthConfig, type Me, type TenantSummary } from "./api";
import { completeLoginIfCallback, startLogin } from "./oidc";

export type Phase =
  | { kind: "booting" }
  | { kind: "unreachable" } // la API no responde
  | { kind: "disabled" } // no hay un proveedor OIDC autorizado: no existe login alternativo
  | { kind: "anonymous"; notice?: string }
  | { kind: "expired" }
  | { kind: "account"; reason: string } // autenticado, pero sin cuenta utilizable
  | { kind: "ready" };

type SessionApi = {
  phase: Phase;
  config: AuthConfig | null;
  me: Me | null;
  tenant: TenantSummary | null;
  login: () => Promise<void>;
  logout: () => void;
  selectTenant: (id: string) => void;
  /** Ejecuta una llamada autenticada; una sesión caducada lleva a la pantalla de sesión expirada. */
  run: <T>(fn: (s: { token: string; tenantId?: string }) => Promise<T>) => Promise<T>;
};

const Ctx = createContext<SessionApi | null>(null);
const TENANT_KEY = "mp.tenant";

function storedTenant(): string | null {
  try {
    return window.localStorage.getItem(TENANT_KEY);
  } catch {
    return null;
  }
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const [phase, setPhase] = useState<Phase>({ kind: "booting" });
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [me, setMe] = useState<Me | null>(null);
  const [tenantId, setTenantId] = useState<string | null>(null);
  const token = useRef<string | null>(null); // solo en memoria
  const timer = useRef<number | undefined>(undefined);

  const expire = useCallback(() => {
    token.current = null;
    window.clearTimeout(timer.current);
    setMe(null);
    setTenantId(null);
    setPhase({ kind: "expired" });
  }, []);

  const loadMe = useCallback(
    async (accessToken: string) => {
      try {
        const result = await api.me({ token: accessToken });
        setMe(result);
        const usable = result.tenants.filter((t) => t.selectable);
        const saved = storedTenant();
        // Sin elección previa: la única empresa disponible o, si solo una no es de demostración, esa.
        const real = usable.filter((t) => !/demo/i.test(t.slug));
        const fallback = usable.length === 1 ? usable[0] : real.length === 1 ? real[0] : undefined;
        const preferred = usable.find((t) => t.id === saved) ?? fallback;
        setTenantId(preferred?.id ?? null);
        setPhase({ kind: "ready" });
      } catch (error) {
        if (error instanceof ApiError && (error.code === "token_expired" || error.code === "invalid_token")) {
          expire();
        } else if (error instanceof ApiError && (error.code === "unknown_user" || error.code === "user_disabled")) {
          token.current = null;
          setPhase({ kind: "account", reason: error.code });
        } else if (error instanceof ApiError && error.code === "network") {
          setPhase({ kind: "unreachable" });
        } else {
          setPhase({ kind: "account", reason: error instanceof ApiError ? error.code : "unknown" });
        }
      }
    },
    [expire],
  );

  useEffect(() => {
    let cancelled = false;
    (async () => {
      let cfg: AuthConfig;
      try {
        cfg = await api.authConfig();
      } catch {
        if (!cancelled) setPhase({ kind: "unreachable" });
        return;
      }
      if (cancelled) return;
      setConfig(cfg);
      if (cfg.dev_login) {
        // Entrada local de desarrollo (empresa demo): solo existe si la API la habilitó en loopback.
        try {
          const dev = await api.devLogin();
          if (cancelled) return;
          token.current = dev.access_token;
          timer.current = window.setTimeout(expire, Math.max(dev.expires_in * 1000 - 5000, 0));
          await loadMe(dev.access_token);
        } catch {
          if (!cancelled) setPhase({ kind: "unreachable" });
        }
        return;
      }
      if (!cfg.enabled) {
        setPhase({ kind: "disabled" });
        return;
      }
      const result = await completeLoginIfCallback(cfg);
      if (cancelled) return;
      if (result.kind === "token") {
        token.current = result.accessToken;
        timer.current = window.setTimeout(expire, Math.max(result.expiresAt - Date.now() - 5000, 0));
        await loadMe(result.accessToken);
      } else if (result.kind === "error") {
        setPhase({ kind: "anonymous", notice: result.reason });
      } else {
        setPhase({ kind: "anonymous" });
      }
    })();
    return () => {
      cancelled = true;
      window.clearTimeout(timer.current);
    };
  }, [expire, loadMe]);

  const run = useCallback<SessionApi["run"]>(
    async (fn) => {
      if (!token.current) throw new ApiError(401, "missing_token");
      try {
        return await fn(tenantId ? { token: token.current, tenantId } : { token: token.current });
      } catch (error) {
        if (error instanceof ApiError && (error.code === "token_expired" || error.code === "invalid_token")) expire();
        throw error;
      }
    },
    [expire, tenantId],
  );

  const value = useMemo<SessionApi>(
    () => ({
      phase,
      config,
      me,
      tenant: me?.tenants.find((t) => t.id === tenantId) ?? null,
      login: async () => {
        if (config) await startLogin(config);
      },
      logout: () => {
        token.current = null;
        window.clearTimeout(timer.current);
        setMe(null);
        setTenantId(null);
        setPhase({ kind: "anonymous" });
      },
      selectTenant: (id: string) => {
        setTenantId(id);
        try {
          window.localStorage.setItem(TENANT_KEY, id); // solo el identificador; el servidor revalida la pertenencia
        } catch {
          /* sin persistencia */
        }
      },
      run,
    }),
    [phase, config, me, tenantId, run],
  );

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useSession(): SessionApi {
  const value = useContext(Ctx);
  if (!value) throw new Error("useSession fuera de SessionProvider");
  return value;
}
