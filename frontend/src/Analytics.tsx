// Analítica comercial: datos observados y simulados por separado; lo que no se puede medir se dice, no se estima.
import { useEffect, useState } from "react";
import { analytics, describeError, type CommercialBoard, type MoneySide, type Ratio } from "./api";
import { Loading } from "./components";
import { useSession } from "./session";

const STAGE: Record<string, string> = { nuevo: "Nuevo", calificado: "Calificado", propuesta: "Propuesta", negociacion: "Negociación", ganado: "Ganado" };
const SOURCE: Record<string, string> = { manual: "Manual", whatsapp: "WhatsApp", sandbox: "Agente de ventas (prueba)", importacion: "Importación CSV", campana: "Campaña" };
type Side = "observado" | "simulado";

const pct = (r: Ratio) => (r.porcentaje === null ? "—" : `${r.porcentaje.toLocaleString("es")} %`);
const money = (v: Record<string, string>) => {
  const parts = Object.entries(v).map(([c, a]) => `${Number(a).toLocaleString("es", { maximumFractionDigits: 2 })} ${c}`);
  return parts.length ? parts.join(" · ") : "—";
};

function RatioNote({ r }: { r: Ratio }) {
  return (
    <span className="muted small">
      {r.parte} de {r.total}
      {r.total > 0 && r.muestra_insuficiente ? " · muestra pequeña, no es tendencia" : ""}
    </span>
  );
}

export function AnalyticsView() {
  const { run, tenant } = useSession();
  const [days, setDays] = useState(90);
  const [side, setSide] = useState<Side>("observado");
  const [data, setData] = useState<CommercialBoard | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    setError("");
    void run((s) => analytics.commercial(s, days)).then(setData).catch((e: unknown) => setError(describeError(e)));
  }, [run, tenant?.id, days]);

  async function download() {
    try {
      const blob = await run((s) => analytics.csv(s));
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "oportunidades.csv";
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      setError(describeError(e));
    }
  }

  if (!data) return error ? <p className="notice notice-error" role="alert">{error}</p> : <Loading />;
  const f = data.embudo[side];
  const m: MoneySide = data.valor_pipeline[side];
  const leads = data.leads[side];
  const fu = data.seguimientos[side];
  const wa = data.whatsapp[side];
  const top = Math.max(1, f.alcanzaron.nuevo ?? 0);
  return (
    <>
      <div className="page-head">
        <div>
          <h2>Analítica comercial</h2>
          <p className="muted">Cifras contadas a partir de los registros. No hay pronósticos: una conversión es una proporción de casos reales, y con menos de {data.muestra_minima} casos se marca como muestra pequeña.</p>
        </div>
        <div className="row">
          <label className="small">Periodo
            <select value={days} onChange={(e) => setDays(Number(e.target.value))}>
              <option value={30}>30 días</option><option value={90}>90 días</option><option value={365}>12 meses</option>
            </select>
          </label>
          <button type="button" className="btn" onClick={() => void download()}>Exportar oportunidades (CSV)</button>
        </div>
      </div>
      {error ? <p className="notice notice-error" role="alert">{error}</p> : null}

      <div className="segmented" role="group" aria-label="Origen de los datos">
        {(["observado", "simulado"] as Side[]).map((s) => (
          <button key={s} type="button" aria-pressed={side === s} onClick={() => setSide(s)}>
            {s === "observado" ? "Datos observados" : "Datos simulados"}
          </button>
        ))}
      </div>
      <p className={`notice ${side === "observado" ? "notice-info" : "notice-warn"}`}>{data.leyenda[side]}</p>

      <div className="kpis">
        <div className="panel kpi"><span className="muted small">Contactos nuevos</span><strong>{leads.total}</strong></div>
        <div className="panel kpi"><span className="muted small">Oportunidades abiertas</span><strong>{f.abiertas}</strong></div>
        <div className="panel kpi"><span className="muted small">Valor abierto (sin ponderar)</span><strong>{money(m.abierto)}</strong>{m.sin_valor ? <span className="muted small">{m.sin_valor} sin valor registrado</span> : null}</div>
        <div className="panel kpi"><span className="muted small">Ganado</span><strong>{money(m.ganado)}</strong></div>
        <div className="panel kpi"><span className="muted small">Tasa de cierre</span><strong>{pct(f.tasa_cierre)}</strong><RatioNote r={f.tasa_cierre} /></div>
        <div className="panel kpi"><span className="muted small">Seguimientos vencidos</span><strong>{fu.vencidos}</strong><span className="muted small">{fu.pendientes} pendientes</span></div>
      </div>

      <div className="analytics-grid">
        <section className="panel">
          <h3>Embudo ({f.oportunidades} oportunidades)</h3>
          <p className="muted small">Cuenta la etapa más avanzada que alcanzó cada oportunidad, aunque después se perdiera.</p>
          <ol className="funnel">
            {Object.entries(f.alcanzaron).map(([stage, n], i) => (
              <li key={stage}>
                <span className="funnel-label">{STAGE[stage]}</span>
                <span className="funnel-bar" style={{ width: `${Math.max(2, (100 * n) / top)}%` }} />
                <span className="funnel-n">{n}</span>
                {i > 0 ? <span className="muted small funnel-conv">{pct(f.conversion[i - 1]!)} desde {STAGE[f.conversion[i - 1]!.de]?.toLowerCase()}</span> : null}
              </li>
            ))}
          </ol>
          {f.motivos_perdida.length ? (
            <>
              <h4>Motivos de pérdida</h4>
              <ul className="small">{f.motivos_perdida.map(([r, n]) => <li key={r}>{r} ({n})</li>)}</ul>
            </>
          ) : null}
        </section>

        <section className="panel">
          <h3>Leads por origen</h3>
          {leads.total ? (
            <table className="table small"><tbody>
              {Object.entries(leads.por_origen).map(([k, n]) => <tr key={k}><td>{SOURCE[k] ?? k}</td><td className="num">{n}</td></tr>)}
            </tbody></table>
          ) : <p className="muted small">Sin contactos en el periodo.</p>}
          <h3>Seguimientos</h3>
          <table className="table small"><tbody>
            <tr><td>Programados</td><td className="num">{fu.programados}</td></tr>
            <tr><td>Cumplidos</td><td className="num">{fu.cumplidos}</td></tr>
            <tr><td>Cumplidos a tiempo</td><td className="num">{pct(fu.cumplidos_a_tiempo)}</td></tr>
          </tbody></table>
        </section>

        <section className="panel">
          <h3>Conversaciones</h3>
          <table className="table small"><tbody>
            <tr><td>Por WhatsApp</td><td className="num">{wa.por_canal.whatsapp ?? 0}</td></tr>
            <tr><td>Pruebas del agente de ventas</td><td className="num">{wa.por_canal.sandbox_agente_ventas ?? 0}</td></tr>
            <tr><td>Mensajes de clientes</td><td className="num">{wa.mensajes_cliente}</td></tr>
            <tr><td>Respuestas del agente</td><td className="num">{wa.respuestas_agente}</td></tr>
            <tr><td>Derivadas a una persona</td><td className="num">{wa.derivadas_a_persona}</td></tr>
            <tr><td>Ventana de 24 h abierta ahora</td><td className="num">{wa.ventana_24h_abierta}</td></tr>
            <tr><td>Registradas en el CRM</td><td className="num">{pct(wa.registradas_en_crm)}</td></tr>
          </tbody></table>
        </section>
      </div>

      <section className="panel">
        <h3>Campañas</h3>
        <p className="muted small">Producción y oportunidades observadas por campaña. Las publicaciones en DEMO o en el simulador no salen a ninguna red; alcance e interacciones no están disponibles hasta conectar las cuentas.</p>
        <div className="table-wrap">
          <table className="table small">
            <thead><tr><th>Campaña</th><th>Estado</th><th className="num">Piezas aprobadas</th><th className="num">Reels aprobados</th><th className="num">Publicadas (DEMO o simulador)</th><th className="num">Publicadas (reales)</th><th className="num">Contactos</th><th className="num">Oportunidades</th><th>Valor ganado</th><th>Alcance</th></tr></thead>
            <tbody>
              {data.campanas.map((c) => (
                <tr key={c.id}>
                  <td>{c.nombre}</td><td>{c.estado.toLowerCase().replace(/_/g, " ")}</td>
                  <td className="num">{c.produccion.piezas_aprobadas}</td><td className="num">{c.produccion.reels_aprobados}</td>
                  <td className="num">{c.publicaciones_simuladas.publicadas_demo}</td><td className="num">{c.publicaciones_reales}</td><td className="num">{c.contactos_observados}</td>
                  <td className="num">{c.oportunidades}</td><td>{money(c.valor.ganado)}</td><td className="muted">No disponible</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="panel">
        <h3>No disponible (no se estima)</h3>
        <ul className="small">{data.no_disponible.map((u) => <li key={u.metrica}><strong>{u.metrica}.</strong> {u.motivo}</li>)}</ul>
      </section>
    </>
  );
}
