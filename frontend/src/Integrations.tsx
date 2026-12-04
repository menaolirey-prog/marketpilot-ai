// Integraciones y activación: estado real de cada conector según el servidor. Sin contraseñas ni botones simulados.
import { useEffect, useState } from "react";
import { describeError, integrations, type Integration } from "./api";
import { Loading } from "./components";
import { useSession } from "./session";
import { SocialConnections } from "./SocialConnections";

const LEVEL = ["No implementado", "Implementado localmente", "Validado con simulador", "Conectado a la API real", "Verificado con cuenta real", "Habilitado para producción"];

export function IntegrationsView() {
  const { run, tenant } = useSession();
  const [items, setItems] = useState<Integration[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    void run((s) => integrations.status(s)).then(setItems).catch((e: unknown) => setError(describeError(e)));
  }, [run, tenant?.id]);

  if (!items) return error ? <p className="notice notice-error" role="alert">{error}</p> : <Loading />;
  const pending = items.flatMap((i) => i.missing.map((m) => `${i.name}: ${m}`));
  return (
    <>
      <div className="page-head">
        <div>
          <h2>Integraciones y activación</h2>
          <p className="muted">Lo que el servidor puede comprobar ahora mismo. Las credenciales nunca se muestran ni se piden por aquí: se configuran en el servidor o mediante autorización oficial (OAuth) cuando exista.</p>
        </div>
      </div>
      <div className="integrations">
        {items.map((i) => (
          <article key={i.key} className="panel">
            <h3>{i.name}</h3>
            <p><span className={`badge state-${i.level >= 3 ? "vigente" : i.level >= 2 ? "programada" : "vencida"}`}>{i.state}</span> · Nivel {i.level}: {LEVEL[i.level]}</p>
            <p className="muted small">{i.evidence}</p>
            <p className="small">Costo: {i.cost}</p>
            {i.missing.length ? (
              <>
                <h4>Falta</h4>
                <ul className="small">{i.missing.map((m) => <li key={m}>{m}</li>)}</ul>
              </>
            ) : null}
          </article>
        ))}
      </div>
      <SocialConnections />
      <section className="panel">
        <h3>Lista única de requisitos pendientes ({pending.length})</h3>
        <ol className="small">{pending.map((p) => <li key={p}>{p}</li>)}</ol>
      </section>
    </>
  );
}
