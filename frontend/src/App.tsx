import { useEffect, useState } from "react";
import { Loading, StateMessage } from "./components";
import { AgentsView } from "./Agents";
import { CampaignsView } from "./Campaigns";
import { StudioView } from "./Studio";
import { ApprovalsView, CatalogView, ProfileView } from "./Kb";
import { LlmView } from "./Llm";
import { MembersView, TenantPicker, WorkspaceView } from "./Screens";
import { useIsDemo } from "./demo";
import { SessionProvider, useSession } from "./session";
import { applyTheme, initialTheme, persistTheme, type Theme } from "./theme";

type View = "workspace" | "profile" | "catalog" | "campaigns" | "studio" | "agents" | "approvals" | "llm" | "members";

function Header({ theme, onToggleTheme }: { theme: Theme; onToggleTheme: () => void }) {
  const demo = useIsDemo();
  const { phase, me, tenant, selectTenant, logout } = useSession();
  const selectable = me?.tenants.filter((t) => t.selectable) ?? [];
  return (
    <header className="topbar">
      <h1 className="brand">MarketPilot&nbsp;AI</h1>
      <div className="topbar-right">
        {demo ? <span className="badge badge-muted" title="Empresa de demostración con datos sintéticos">Demo</span> : null}
        {phase.kind === "ready" && selectable.length > 1 ? (
          <label className="inline">
            <span className="sr-only">Empresa activa</span>
            <select value={tenant?.id ?? ""} onChange={(e) => selectTenant(e.target.value)}>
              {tenant ? null : <option value="">Elige una empresa…</option>}
              {selectable.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                </option>
              ))}
            </select>
          </label>
        ) : null}
        <button
          type="button"
          className="btn btn-quiet"
          onClick={onToggleTheme}
          aria-label={theme === "dark" ? "Cambiar a tema claro" : "Cambiar a tema oscuro"}
        >
          {theme === "dark" ? "Tema claro" : "Tema oscuro"}
        </button>
        {phase.kind === "ready" ? (
          <button type="button" className="btn btn-quiet" onClick={logout}>
            Cerrar sesión
          </button>
        ) : null}
      </div>
    </header>
  );
}

function Body() {
  const { phase, login, logout, tenant } = useSession();
  const [view, setView] = useState<View>("workspace");

  useEffect(() => setView("workspace"), [tenant?.id]);

  switch (phase.kind) {
    case "booting":
      return <Loading label="Iniciando…" />;
    case "unreachable":
      return (
        <StateMessage title="Servicio no disponible" tone="danger">
          No se pudo conectar con el servidor. Inténtalo de nuevo en unos minutos.
        </StateMessage>
      );
    case "disabled":
      return (
        <StateMessage title="Inicio de sesión no configurado" tone="warning">
          Este entorno todavía no tiene un proveedor de identidad autorizado, así que no se puede iniciar sesión. No existe un acceso
          alternativo.
        </StateMessage>
      );
    case "expired":
      return (
        <StateMessage
          title="Tu sesión ha expirado"
          tone="warning"
          action={
            <button type="button" className="btn btn-primary" onClick={() => void login()}>
              Iniciar sesión de nuevo
            </button>
          }
        >
          Por seguridad la sesión caduca. Vuelve a identificarte para continuar.
        </StateMessage>
      );
    case "account":
      return (
        <StateMessage
          title={phase.reason === "user_disabled" ? "Cuenta deshabilitada" : "Cuenta sin alta en la plataforma"}
          tone="warning"
          action={
            <button type="button" className="btn" onClick={logout}>
              Volver
            </button>
          }
        >
          {phase.reason === "user_disabled"
            ? "Tu cuenta está deshabilitada. Contacta con el administrador."
            : "Tu identidad es válida, pero todavía no está dada de alta en MarketPilot AI. Contacta con el administrador de tu empresa."}
        </StateMessage>
      );
    case "anonymous":
      return (
        <section className="signin">
          <h2>Accede a tu espacio de trabajo</h2>
          {phase.notice ? (
            <p className="notice notice-error" role="alert">
              {phase.notice}
            </p>
          ) : null}
          <p className="muted">Te identificarás con el proveedor de identidad de tu organización.</p>
          <button type="button" className="btn btn-primary" onClick={() => void login()}>
            Iniciar sesión
          </button>
        </section>
      );
    case "ready":
      if (!tenant) return <TenantPicker />;
      return (
        <>
          <nav className="tabs" aria-label="Secciones">
            {(
              [
                ["workspace", "Espacio de trabajo", true],
                ["profile", "Información empresarial", true],
                ["catalog", "Productos y servicios", true],
                ["campaigns", "Campañas", true],
                ["studio", "Estudio creativo", true],
                ["agents", "Agentes", true],
                ["approvals", "Aprobaciones", tenant.role === "owner" || tenant.role === "approver"],
                ["llm", "Uso de IA", ["owner", "admin", "approver"].includes(tenant.role)],
                ["members", "Miembros", tenant.role === "owner" || tenant.role === "admin"],
              ] as [View, string, boolean][]
            )
              .filter(([, , visible]) => visible)
              .map(([key, label]) => (
                <button key={key} type="button" aria-current={view === key ? "page" : undefined} onClick={() => setView(key)}>
                  {label}
                </button>
              ))}
          </nav>
          {view === "members" ? (
            <MembersView />
          ) : view === "profile" ? (
            <ProfileView />
          ) : view === "catalog" ? (
            <CatalogView />
          ) : view === "campaigns" ? (
            <CampaignsView />
          ) : view === "studio" ? (
            <StudioView />
          ) : view === "agents" ? (
            <AgentsView />
          ) : view === "llm" ? (
            <LlmView />
          ) : view === "approvals" ? (
            <ApprovalsView />
          ) : (
            <WorkspaceView onOpenMembers={() => setView("members")} />
          )}
        </>
      );
  }
}

export function App() {
  const [theme, setTheme] = useState<Theme>(initialTheme);

  useEffect(() => {
    applyTheme(theme);
  }, [theme]);

  function toggle() {
    const next: Theme = theme === "dark" ? "light" : "dark";
    persistTheme(next);
    setTheme(next);
  }

  return (
    <SessionProvider>
      <Header theme={theme} onToggleTheme={toggle} />
      <main>
        <Body />
      </main>
    </SessionProvider>
  );
}
