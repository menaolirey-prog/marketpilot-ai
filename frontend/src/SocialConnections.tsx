// Cuentas de redes: simulador del contrato oficial o autorización OAuth real (la persona inicia sesión
// en facebook.com / linkedin.com; MarketPilot nunca ve ni pide contraseñas).
import { useCallback, useEffect, useState } from "react";
import { describeError, socialApi, type SocialState } from "./api";
import { useSession } from "./session";

const KIND: Record<string, string> = { facebook_page: "Página de Facebook", instagram: "Instagram profesional", linkedin_member: "LinkedIn (perfil)", linkedin_organization: "LinkedIn (página de empresa)" };
const PROVIDER: Record<string, string> = { meta: "Meta (Facebook e Instagram)", linkedin: "LinkedIn" };

export function SocialConnections() {
  const { run, tenant } = useSession();
  const canManage = tenant?.role === "owner" || tenant?.role === "admin";
  const [data, setData] = useState<SocialState | null>(null);
  const [error, setError] = useState("");
  const [note, setNote] = useState(() => {
    const q = new URLSearchParams(window.location.search).get("integraciones");
    return q === "conectado" ? "Cuenta conectada con autorización oficial." : q === "cancelado" ? "Autorización cancelada." : q === "error" ? "La plataforma rechazó la autorización." : "";
  });
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => setData(await run((s) => socialApi.state(s))), [run]);
  useEffect(() => { void load().catch((e: unknown) => setError(describeError(e))); }, [load, tenant?.id]);

  async function act(work: () => Promise<unknown>, done: string) {
    setBusy(true); setError(""); setNote("");
    try { await work(); await load(); setNote(done); } catch (e) { setError(describeError(e)); } finally { setBusy(false); }
  }
  async function connectReal(provider: string) {
    setBusy(true); setError("");
    try {
      const { authorize_url } = await run((s) => socialApi.start(s, provider, true));
      window.location.assign(authorize_url);
    } catch (e) {
      setError(describeError(e));
      setBusy(false);
    }
  }

  if (!data) return error ? <p className="notice notice-error" role="alert">{error}</p> : null;
  return (
    <section className="panel">
      <h3>Cuentas para publicar</h3>
      <p className="muted small">El simulador ejecuta el mismo código que la conexión real contra una copia del contrato de las API oficiales: sirve para probar sin publicar. La conexión real abre la página oficial de la plataforma para que una persona administradora autorice; los permisos se pueden retirar allí en cualquier momento.</p>
      {error ? <p className="notice notice-error" role="alert">{error}</p> : null}
      {note ? <p className="notice notice-info" role="status">{note}</p> : null}
      {data.connections.length ? (
        <ul className="social-list">
          {data.connections.map((c) => (
            <li key={c.id}>
              <span>{KIND[c.kind]} · <strong>{c.display_name}</strong></span>
              <span className={`badge ${c.mode === "real" ? "state-vencida" : "state-programada"}`}>{c.mode === "real" ? "Cuenta real" : "Simulador"}</span>
              {c.token_expires_at ? <span className="muted small">autorización hasta {new Date(c.token_expires_at).toLocaleDateString("es")}</span> : null}
              {canManage ? <button type="button" className="btn small" disabled={busy} onClick={() => { if (window.confirm("¿Dejar de usar esta cuenta en MarketPilot?")) void act(() => run((s) => socialApi.revoke(s, c.id)), "Conexión retirada. Si era real, retira también el acceso en la plataforma."); }}>Retirar</button> : null}
            </li>
          ))}
        </ul>
      ) : <p className="muted small">No hay cuentas conectadas.</p>}
      {canManage ? (
        <div className="social-providers">
          {(["meta", "linkedin"] as const).map((p) => (
            <div key={p} className="subpanel">
              <h4>{PROVIDER[p]}</h4>
              <div className="row wrap">
                <button type="button" className="btn" disabled={busy} onClick={() => void act(() => run((s) => socialApi.simulate(s, p)), "Cuentas del simulador conectadas.")}>Conectar simulador</button>
                <button type="button" className="btn btn-primary" disabled={busy || data.oauth_missing[p]!.length > 0} onClick={() => void connectReal(p)}>Conectar cuenta real</button>
              </div>
              {data.oauth_missing[p]!.length ? (
                <>
                  <p className="small">Para la conexión real falta en el servidor:</p>
                  <ul className="small">{data.oauth_missing[p]!.map((m) => <li key={m}>{m}</li>)}</ul>
                </>
              ) : null}
            </div>
          ))}
        </div>
      ) : <p className="muted small">Solo una persona con rol de administración puede conectar cuentas.</p>}
      <p className="small">{data.real_publishing_enabled ? "La publicación real está habilitada en el servidor: cada publicación real necesita la confirmación de una segunda persona." : "La publicación real está desactivada en el servidor."}</p>
    </section>
  );
}
