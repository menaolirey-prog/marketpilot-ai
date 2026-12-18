import { useCallback, useEffect, useState } from "react";
import { agents, api, campaigns, creative, kb, llm, type AgentRun, type Campaign, type KbEntry, type Workspace } from "./api";
import { Loading, ModeBadge, RoleBadge, RunStatusBadge } from "./components";
import { Meter, PageHeader, StatCard, StatRow } from "./ui";
import { ErrorState } from "./Screens";
import { useSession } from "./session";
import type { View } from "./views";

const FLOW: [string, string, string[]][] = [
  ["borrador", "Borrador", ["BORRADOR"]],
  ["generando", "En generación o validación", ["GENERANDO_ESTRATEGIA", "GENERANDO_CONTENIDO", "VALIDANDO_AFIRMACIONES"]],
  ["revision", "En revisión", ["ESTRATEGIA_EN_REVISION", "CONTENIDO_EN_REVISION"]],
  ["estrategia", "Estrategia aprobada", ["ESTRATEGIA_APROBADA"]],
  ["aprobada", "Contenido aprobado", ["CONTENIDO_APROBADO"]],
  ["atencion", "Bloqueada o fallida", ["CONTENIDO_BLOQUEADO", "FALLIDA"]],
];
const IDLE = new Set(["BORRADOR", "CONTENIDO_APROBADO", "CANCELADA", "FALLIDA"]);
const AGENT_NAME: Record<string, string> = { strategy: "Estrategia", content: "Contenido", sales: "Ventas", research: "Investigación" };

type Data = {
  workspace: Workspace;
  campaigns: Campaign[];
  entries: KbEntry[];
  kbPending: number;
  creativePending: number;
  pieces: number;
  partialPieces: boolean;
  provider: { title: string; detail: string } | null;
  runs: AgentRun[];
};

const MAX_PIECE_LOOKUPS = 12;

export function Dashboard({ onNavigate }: { onNavigate: (view: View) => void }) {
  const { run, tenant } = useSession();
  const [data, setData] = useState<Data | null>(null);
  const [error, setError] = useState<unknown>(null);
  const role = tenant?.role ?? "viewer";
  const canApprove = role === "owner" || role === "approver";
  const canWrite = role !== "viewer";

  const load = useCallback(async () => {
    // Cada fuente es independiente: si el rol no permite una, el resto del panel sigue.
    const optional = async <T,>(work: Promise<T>, fallback: T) => work.catch(() => fallback);
    const [workspace, list, entries, profile] = await Promise.all([
      run((s) => api.workspace(s)),
      run((s) => campaigns.list(s)),
      run((s) => kb.entries(s)),
      optional(run((s) => kb.profile(s)), null),
    ]);
    const [approvals, kits, photos, runs] = await Promise.all([
      canApprove ? optional(run((s) => kb.approvals(s)), []) : Promise.resolve([]),
      optional(run((s) => creative.kits(s)), []),
      optional(run((s) => creative.photos(s)), []),
      optional(run((s) => agents.runs(s)), []),
    ]);
    const withPieces = list.filter((c) => c.state === "CONTENIDO_APROBADO");
    const pieceLists = await Promise.all(
      withPieces.slice(0, MAX_PIECE_LOOKUPS).map((c) => optional(run((s) => creative.pieces(s, c.id)), [])),
    );
    const pieces = pieceLists.flat();
    let provider: Data["provider"] = null;
    if (role === "owner" || role === "admin") {
      const settings = await optional(run((s) => llm.settings(s)), undefined);
      if (settings === null) provider = { title: "Sin configurar", detail: "No se envía información a ningún proveedor y no se puede generar contenido." };
      else if (settings) {
        provider = settings.provider === "mock"
          ? { title: "IA simulada (demostración)", detail: "Las generaciones son de demostración. No salen datos a ningún proveedor externo." }
          : { title: `IA real: ${settings.provider}`, detail: `Modelo ${settings.model}. Las generaciones envían información de la empresa a este proveedor.` };
      }
    }
    setData({
      workspace,
      campaigns: list,
      entries: profile ? [profile, ...entries.filter((e) => e.id !== profile.id)] : entries,
      kbPending: approvals.length,
      creativePending:
        kits.filter((k) => k.status === "borrador").length +
        photos.filter((p) => p.status === "borrador").length +
        new Set(pieces.filter((p) => p.status === "borrador").map((p) => p.render_id)).size,
      pieces: pieces.length,
      partialPieces: withPieces.length > MAX_PIECE_LOOKUPS,
      provider,
      runs: runs.slice(0, 6),
    });
  }, [run, role, canApprove]);

  useEffect(() => {
    setData(null);
    setError(null);
    load().catch((e: unknown) => setError(e));
  }, [load, tenant?.id]);

  if (error) return <ErrorState error={error} />;
  if (!data) return <Loading label="Cargando el panel…" />;

  const count = (states: string[]) => data.campaigns.filter((c) => states.includes(c.state)).length;
  const active = data.campaigns.filter((c) => !IDLE.has(c.state)).length;
  const offers = data.entries.filter((e) => e.kind !== "business_profile");
  const drafts = data.entries.filter((e) => e.latest?.status === "PENDIENTE" && !e.latest.submitted_at).length;
  const campaignReviews = count(["ESTRATEGIA_EN_REVISION", "CONTENIDO_EN_REVISION"]);
  const pending = data.kbPending + data.creativePending + campaignReviews;
  const max = Math.max(1, ...FLOW.map(([, , states]) => count(states)));

  return (
    <section aria-labelledby="dash-title">
      <PageHeader
        id="dash-title"
        title={data.workspace.name}
        description={<>Resumen del espacio de trabajo <RoleBadge role={data.workspace.role} />{" "} {data.workspace.is_demo ? <span className="badge state-demo">Demostración</span> : null}</>}
        actions={<>
          <div className="row wrap">
            {canWrite ? (
              <button type="button" className="btn btn-primary" onClick={() => onNavigate("campaigns")}>Gestionar campañas</button>
            ) : null}
            <button type="button" className="btn" onClick={() => onNavigate("studio")}>Abrir estudio creativo</button>
          </div>
        </>}
      />

      <StatRow label="Resumen">
        <StatCard value={active} label="Campañas en curso" hint={`${count(["BORRADOR"])} en borrador`} onClick={() => onNavigate("campaigns")} />
        <StatCard value={offers.length} label="Productos y servicios registrados" onClick={() => onNavigate("catalog")} />
        <StatCard
          value={pending}
          label={canApprove ? "Esperan tu aprobación" : "Revisiones visibles para tu rol"}
          tone={canApprove && pending > 0 ? "attention" : undefined}
          onClick={() => onNavigate(canApprove ? "approvals" : "campaigns")}
        />
        <StatCard
          value={data.pieces}
          label="Piezas creativas"
          hint={data.partialPieces ? `De las ${MAX_PIECE_LOOKUPS} campañas más recientes` : undefined}
          onClick={() => onNavigate("studio")}
        />
      </StatRow>

      <div className="dash">
        <div>
          <article className="panel">
            <h3>Flujo de campañas</h3>
            {data.campaigns.length === 0 ? <p className="muted">Todavía no hay campañas.</p> : (
              <ul className="flow">
                {FLOW.map(([key, label, states]) => (
                  <li key={key}>
                    <span>{label}</span>
                    <Meter value={count(states)} max={max} />
                    <b>{count(states)}</b>
                  </li>
                ))}
              </ul>
            )}
          </article>
          <article className="panel">
            <h3>Actividad reciente de agentes</h3>
            {data.runs.length === 0 ? <p className="muted">Todavía no hay ejecuciones registradas.</p> : (
              <ul className="rows">
                {data.runs.map((r) => (
                  <li key={r.id}>
                    <span>{AGENT_NAME[r.agent] ?? r.agent} <ModeBadge mode={r.mode} /> <RunStatusBadge status={r.status} /></span>
                    <span className="muted small">{new Date(r.started_at).toLocaleString("es")}</span>
                  </li>
                ))}
              </ul>
            )}
          </article>
        </div>
        <div>
          <article className="panel">
            <h3>Siguientes pasos</h3>
            <ul className="rows">
              {drafts > 0 ? (
                <li><span>{drafts === 1 ? "1 registro" : `${drafts} registros`} de la base de conocimiento sin enviar</span><button type="button" className="link" onClick={() => onNavigate("catalog")}>Revisar</button></li>
              ) : null}
              {data.kbPending > 0 ? (
                <li><span>{data.kbPending} registro(s) por aprobar</span><button type="button" className="link" onClick={() => onNavigate("approvals")}>Abrir</button></li>
              ) : null}
              {data.creativePending > 0 ? (
                <li><span>{data.creativePending === 1 ? "1 elemento creativo" : `${data.creativePending} elementos creativos`} en borrador</span><button type="button" className="link" onClick={() => onNavigate("studio")}>Abrir</button></li>
              ) : null}
              {campaignReviews > 0 ? (
                <li><span>{campaignReviews === 1 ? "1 campaña" : `${campaignReviews} campañas`} en revisión</span><button type="button" className="link" onClick={() => onNavigate("campaigns")}>Abrir</button></li>
              ) : null}
              {drafts + data.kbPending + data.creativePending + campaignReviews === 0 ? <li><span className="muted">No hay tareas pendientes.</span></li> : null}
            </ul>
          </article>
          <article className="panel">
            <h3>Proveedor de IA</h3>
            {data.provider ? (
              <>
                <p><strong>{data.provider.title}</strong></p>
                <p className="muted">{data.provider.detail}</p>
                <button type="button" className="btn" onClick={() => onNavigate("settings")}>Ver configuración y consumo</button>
              </>
            ) : (
              <p className="muted">La configuración del proveedor solo es visible para propietarios y administradores.</p>
            )}
          </article>
        </div>
      </div>
    </section>
  );
}
