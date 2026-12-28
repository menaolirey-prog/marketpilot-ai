import { useEffect, useRef, useState, type ReactNode } from "react";
import { AgentsView } from "./Agents";
import { CalendarView } from "./Calendar";
import { CampaignsView } from "./Campaigns";
import { Loading, RoleBadge, StateMessage } from "./components";
import { Dashboard } from "./Dashboard";
import { useIsDemo } from "./demo";
import { Icon } from "./icons";
import { ApprovalsView, CatalogView, ProfileView } from "./Kb";
import { LlmView } from "./Llm";
import { MembersView, TenantPicker, WorkspaceView } from "./Screens";
import { SessionProvider, useSession } from "./session";
import { StudioView } from "./Studio";
import { applyTheme, initialTheme, persistTheme, type Theme } from "./theme";
import { CrmView } from "./Crm";
import { AgendaView } from "./Agenda";
import { AnalyticsView } from "./Analytics";
import { IntegrationsView } from "./Integrations";
import { TrendsView } from "./Trends";
import { WhatsAppView } from "./WhatsApp";
import { Tabs } from "./ui";
import { WeekView } from "./Week";
import type { View } from "./views";

type Section = { key: string; label: string; icon: string; tabs: [View, string, string[] | null][] };

/** Cinco secciones por lo que la persona quiere hacer; las pantallas de cada una son sus pestañas. */
const SECTIONS: Section[] = [
  { key: "week", label: "Tu semana", icon: "dashboard", tabs: [["week", "Tu semana", null]] },
  {
    key: "content", label: "Contenido", icon: "campaigns",
    tabs: [["campaigns", "Campañas", null], ["studio", "Estudio creativo", null], ["calendar", "Calendario", null], ["trends", "Tendencias", null]],
  },
  { key: "clients", label: "Clientes", icon: "team", tabs: [["crm", "CRM", null], ["whatsapp", "WhatsApp", null], ["agenda", "Agenda", null]] },
  { key: "results", label: "Resultados", icon: "analytics", tabs: [["analytics", "Analítica", null], ["dashboard", "Resumen", null]] },
  {
    key: "company", label: "Mi empresa", icon: "company",
    tabs: [["profile", "Información", null], ["catalog", "Productos y servicios", null], ["approvals", "Aprobaciones", ["owner", "approver"]]],
  },
];
/** Lo técnico, aparte: no hace falta para el trabajo diario. */
const SETTINGS: Section = {
  key: "settings", label: "Configuración", icon: "settings",
  tabs: [["settings", "General e IA", null], ["members", "Equipo", ["owner", "admin"]], ["integrations", "Integraciones", null], ["agents", "Agentes IA", null]],
};
const COLLAPSE_KEY = "mp.sidebar";

function readCollapsed(): boolean {
  try {
    return window.localStorage.getItem(COLLAPSE_KEY) === "1";
  } catch {
    return false;
  }
}

function Brand() {
  return (
    <h1 className="brand">
      <span className="brand-mark"><Icon name="campaigns" size={16} /></span>
      MarketPilot&nbsp;AI
    </h1>
  );
}

type ThemeProps = { theme: Theme; onToggleTheme: () => void };

function ThemeButton({ theme, onToggleTheme }: ThemeProps) {
  const label = theme === "dark" ? "Cambiar a tema claro" : "Cambiar a tema oscuro";
  return (
    <button type="button" className="btn btn-quiet icon-btn" onClick={onToggleTheme} aria-label={label} title={label}>
      <Icon name={theme === "dark" ? "sun" : "moon"} />
    </button>
  );
}

/** Configuración: accesos del usuario y, si el rol lo permite, proveedor de IA, presupuesto y consumo. */
function SettingsView({ onOpenMembers }: { onOpenMembers: () => void }) {
  const { tenant } = useSession();
  const showAi = ["owner", "admin", "approver"].includes(tenant?.role ?? "");
  return (
    <>
      <WorkspaceView onOpenMembers={onOpenMembers} />
      {showAi ? <LlmView /> : <p className="muted">El proveedor de IA y el consumo solo son visibles para propietarios, administradores y aprobadores.</p>}
    </>
  );
}

function Page({ view, onNavigate }: { view: View; onNavigate: (v: View) => void }): ReactNode {
  switch (view) {
    case "week":
      return <WeekView onNavigate={onNavigate} />;
    case "dashboard":
      return <Dashboard onNavigate={onNavigate} />;
    case "campaigns":
      return <CampaignsView />;
    case "studio":
      return <StudioView />;
    case "calendar":
      return <CalendarView onNavigate={onNavigate} />;
    case "trends":
      return <TrendsView onNavigate={onNavigate} />;
    case "whatsapp":
      return <WhatsAppView onNavigate={onNavigate} />;
    case "crm":
      return <CrmView />;
    case "agents":
      return <AgentsView />;
    case "profile":
      return <ProfileView />;
    case "catalog":
      return <CatalogView />;
    case "approvals":
      return <ApprovalsView />;
    case "members":
      return <MembersView />;
    case "agenda":
      return <AgendaView />;
    case "analytics":
      return <AnalyticsView />;
    case "integrations":
      return <IntegrationsView />;
    case "settings":
      return <SettingsView onOpenMembers={() => onNavigate("members")} />;
  }
}

function Workbench(props: ThemeProps) {
  const { me, tenant, selectTenant, logout } = useSession();
  const demo = useIsDemo();
  const [view, setView] = useState<View>("week");
  const [collapsed, setCollapsed] = useState(readCollapsed);
  const [open, setOpen] = useState(false);
  const menuButton = useRef<HTMLButtonElement>(null);
  const selectable = me?.tenants.filter((t) => t.selectable) ?? [];

  useEffect(() => setView("week"), [tenant?.id]);
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      setOpen(false);
      menuButton.current?.focus();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  function navigate(next: View) {
    setView(next);
    setOpen(false);
    window.scrollTo(0, 0);
  }

  function toggleCollapsed() {
    const next = !collapsed;
    try {
      window.localStorage.setItem(COLLAPSE_KEY, next ? "1" : "0");
    } catch {
      /* sin persistencia */
    }
    setCollapsed(next);
  }

  const tabsOf = (section: Section) => section.tabs.filter(([, , roles]) => tenant !== null && (!roles || roles.includes(tenant.role)));
  const active = [...SECTIONS, SETTINGS].find((x) => x.tabs.some(([key]) => key === view));
  const activeTabs = active ? tabsOf(active) : [];
  const navButton = (section: Section) => {
    const first = tabsOf(section)[0];
    if (!first) return null;
    return (
      <button key={section.key} type="button" aria-current={active === section ? "page" : undefined} onClick={() => navigate(first[0])} title={collapsed ? section.label : undefined} aria-label={section.label}>
        <Icon name={section.icon} />
        <span className="nav-label">{section.label}</span>
      </button>
    );
  };
  const collapseLabel = collapsed ? "Expandir el menú lateral" : "Contraer el menú lateral";

  return (
    <div className={`app${collapsed ? " is-collapsed" : ""}${open ? " is-open" : ""}`}>
      <a className="skip" href="#contenido">Saltar al contenido</a>
      <aside className="sidebar" id="sidebar">
        <div className="brand-row">
          <Brand />
          <button type="button" className="btn btn-quiet icon-btn collapse-btn" onClick={toggleCollapsed} aria-label={collapseLabel} title={collapseLabel} aria-expanded={!collapsed}>
            <Icon name="collapse" />
          </button>
        </div>
        <div className="company">
          {selectable.length > 1 ? (
            <select aria-label="Empresa activa" value={tenant?.id ?? ""} onChange={(e) => selectTenant(e.target.value)}>
              {tenant ? null : <option value="">Elige una empresa…</option>}
              {selectable.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
            </select>
          ) : (
            <strong>{tenant?.name}</strong>
          )}
          {demo ? <span className="badge state-demo" title="Empresa de demostración con datos sintéticos">Demo: datos ficticios</span> : null}
        </div>
        <nav className="nav" aria-label="Secciones">
          <div className="nav-group">{SECTIONS.map(navButton)}</div>
          <div className="nav-group nav-foot">{navButton(SETTINGS)}</div>
        </nav>
        <div className="side-foot">
          <div className="who">
            {tenant ? <RoleBadge role={tenant.role} /> : null}
          </div>
          <div className="side-actions">
            <ThemeButton {...props} />
            <button type="button" className="btn btn-quiet icon-btn" onClick={logout} aria-label="Cerrar sesión" title="Cerrar sesión">
              <Icon name="logout" />
            </button>
          </div>
        </div>
      </aside>
      <button type="button" className="scrim" aria-label="Cerrar el menú" tabIndex={-1} onClick={() => setOpen(false)} />
      <div className="content">
        <div className="mobile-bar">
          <button ref={menuButton} type="button" className="btn icon-btn" aria-label="Abrir el menú" aria-controls="sidebar" aria-expanded={open} onClick={() => setOpen(true)}>
            <Icon name="menu" />
          </button>
          <strong>{tenant?.name ?? "MarketPilot AI"}</strong>
        </div>
        {/* la clave descarta todo el estado de la empresa anterior */}
        <main id="contenido" tabIndex={-1} key={tenant?.id ?? "none"}>
          {tenant && active && activeTabs.length > 1 ? (
            <Tabs label={active.label} items={activeTabs.map(([key, label]) => [key, label] as const)} value={view} onChange={navigate} />
          ) : null}
          {tenant ? <Page view={view} onNavigate={navigate} /> : <TenantPicker />}
        </main>
      </div>
    </div>
  );
}

function PublicScreen() {
  const { phase, login, logout } = useSession();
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
          action={<button type="button" className="btn btn-primary" onClick={() => void login()}>Iniciar sesión de nuevo</button>}
        >
          Por seguridad la sesión caduca. Vuelve a identificarte para continuar.
        </StateMessage>
      );
    case "account":
      return (
        <StateMessage
          title={phase.reason === "user_disabled" ? "Cuenta deshabilitada" : "Cuenta sin alta en la plataforma"}
          tone="warning"
          action={<button type="button" className="btn" onClick={logout}>Volver</button>}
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
          {phase.notice ? <p className="notice notice-error" role="alert">{phase.notice}</p> : null}
          <p className="muted">Te identificarás con el proveedor de identidad de tu organización.</p>
          <button type="button" className="btn btn-primary" onClick={() => void login()}>Iniciar sesión</button>
        </section>
      );
    case "ready":
      return null;
  }
}

function Shell(props: ThemeProps) {
  const { phase } = useSession();
  if (phase.kind === "ready") return <Workbench {...props} />;
  return (
    <>
      <header className="public-bar">
        <Brand />
        <ThemeButton {...props} />
      </header>
      <main>
        <PublicScreen />
      </main>
    </>
  );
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
      <Shell theme={theme} onToggleTheme={toggle} />
    </SessionProvider>
  );
}
