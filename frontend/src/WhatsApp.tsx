// WhatsApp Business: bandeja por número conectado, simulador contractual y borradores. Nada se envía.
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { agents, crm, describeError, whatsapp, type ConversationDetail, type WaInbox, type WaStatus } from "./api";
import { Loading } from "./components";
import { useSession } from "./session";
import { FreeSlots } from "./FreeSlots";
import type { View } from "./views";

const INTENT: Record<string, string> = { precio: "Precio", compra: "Quiere comprar", reunion: "Pide reunión", informacion: "Información", objecion: "Objeción", queja: "Queja" };
const when = (iso: string) => new Date(iso).toLocaleString("es", { dateStyle: "short", timeStyle: "short" });

export function WhatsAppView({ onNavigate }: { onNavigate: (v: View) => void }) {
  const { run, tenant } = useSession();
  const [state, setState] = useState<WaStatus | null>(null);
  const [items, setItems] = useState<WaInbox[]>([]);
  const [open, setOpen] = useState<ConversationDetail | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const role = tenant?.role ?? "viewer";
  const canWrite = role !== "viewer";
  const canManage = role === "owner" || role === "admin";

  const load = useCallback(async () => {
    setState(await run((s) => whatsapp.status(s)));
    setItems(await run((s) => whatsapp.inbox(s)));
  }, [run]);
  useEffect(() => { void load().catch((e: unknown) => setError(describeError(e))); }, [load, tenant?.id]);

  async function act(work: () => Promise<string | void>) {
    setBusy(true); setError(""); setNote("");
    try {
      const msg = await work();
      if (msg) setNote(msg);
      await load();
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(false);
    }
  }
  const show = (id: string) => void act(async () => { setOpen(await run((s) => agents.conversation(s, id))); });

  function saveAccount(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    void act(async () => { await run((s) => whatsapp.saveAccount(s, String(f.get("phone_number_id")), String(f.get("display_phone") || ""))); return "Número guardado."; });
  }
  function simulate(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const f = new FormData(form);
    void act(async () => {
      const r = await run((s) => whatsapp.simulate(s, String(f.get("wa_id")), String(f.get("name")), String(f.get("body"))));
      form.reset();
      return r.stored ? "Mensaje simulado recibido por la misma ruta que el webhook real." : "Mensaje repetido: no se duplicó.";
    });
  }

  if (!state) return error ? <p className="notice notice-error" role="alert">{error}</p> : <Loading />;
  return (
    <>
      <div className="page-head">
        <div>
          <h2>WhatsApp Business</h2>
          <p className="muted">Bandeja de la API oficial de WhatsApp Cloud. Las respuestas son borradores para una persona: el envío está deshabilitado.</p>
        </div>
      </div>
      {error ? <p className="notice notice-error" role="alert">{error}</p> : null}
      {note ? <p className="notice notice-info" role="status">{note}</p> : null}
      <section className="panel">
        <h3>Conexión</h3>
        <ul>
          <li>Servidor: {state.server_configured ? "secreto de la app, token de verificación y rol de enrutamiento configurados" : "pendiente: falta el secreto de la app de Meta, el token de verificación o el rol de enrutamiento (el webhook rechaza todo)"}</li>
          <li>Número: {state.account ? `${state.account.display_phone || "sin mostrar"} · ID ${state.account.phone_number_id} · modo ${state.account.mode}${state.account.active ? "" : " · inactivo"}` : "sin conectar"}</li>
          <li>URL del webhook para Meta: <code>https://SU-DOMINIO/api{state.webhook_path}</code> (requiere HTTPS público)</li>
          <li>Envío: {state.sending}</li>
        </ul>
        {canManage ? (
          <form className="row wrap" onSubmit={saveAccount}>
            <label>Phone Number ID<input name="phone_number_id" required pattern="[0-9]{5,30}" defaultValue={state.account?.phone_number_id ?? ""} /></label>
            <label>Número visible<input name="display_phone" maxLength={30} defaultValue={state.account?.display_phone ?? ""} /></label>
            <button type="submit" className="btn" disabled={busy}>Guardar número</button>
          </form>
        ) : null}
      </section>
      {canWrite && state.account ? (
        <section className="panel">
          <h3>Simulador contractual</h3>
          <p className="muted small">Construye un mensaje con el formato oficial del webhook, lo firma y lo procesa con el mismo código que uno real. Queda marcado como SIMULADO.</p>
          <form className="row wrap" onSubmit={simulate}>
            <label>Número (sin +)<input name="wa_id" required pattern="[1-9][0-9]{7,14}" defaultValue="5215500000001" /></label>
            <label>Nombre<input name="name" required maxLength={80} defaultValue="Prospecto simulado" /></label>
            <label>Mensaje<input name="body" required maxLength={1000} placeholder="Hola, ¿cuánto cuesta…?" /></label>
            <button type="submit" className="btn" disabled={busy}>Recibir mensaje simulado</button>
          </form>
        </section>
      ) : null}
      <section className="panel">
        <h3>Bandeja ({items.length})</h3>
        {items.length === 0 ? <p className="muted">Sin conversaciones de WhatsApp.</p> : null}
        <ul className="wa-inbox">
          {items.map((c) => (
            <li key={c.id}>
              <button type="button" className="link" onClick={() => show(c.id)}>{c.contact_name}</button>
              {c.synthetic ? <span className="badge">SIMULADO</span> : null} <span className="badge">{c.status}</span>
              <span className="muted small"> +{c.wa_id} · {c.last_inbound_at ? when(c.last_inbound_at) : ""} · ventana de 24 h {c.window_open ? "abierta" : "cerrada (solo plantillas aprobadas)"}</span>
              <div className="small">{c.last_message}</div>
              {c.intents.length ? <div className="muted small">Detectado: {c.intents.map((i) => INTENT[i] ?? i).join(", ")}</div> : null}
            </li>
          ))}
        </ul>
      </section>
      {open ? (
        <section className="panel" aria-label="Conversación de WhatsApp">
          <h3>{open.contact_name}</h3>
          <ol className="chat">
            {open.messages.map((m) => (
              <li key={m.id} className={`msg msg-${m.role}`}>
                <strong>{m.role === "agente" ? "Borrador del agente (no enviado)" : m.role}</strong> {m.body}
              </li>
            ))}
          </ol>
          {canWrite ? (
            <div className="row wrap">
              <button type="button" className="btn" disabled={busy || open.status !== "abierta"} onClick={() => void act(async () => {
                const r = await run((s) => whatsapp.draft(s, open.id));
                setOpen(await run((s) => agents.conversation(s, open.id)));
                return r.status === "ok" ? "Borrador listo. No se envió nada." : `El agente no propuso respuesta (${r.error_code ?? r.status}).`;
              })}>Proponer respuesta con IA</button>
              <button type="button" className="btn" disabled={busy} onClick={() => void act(async () => {
                const r = await run((s) => crm.fromConversation(s, open.id));
                return r.replayed ? "Actualizado en el CRM." : "Contacto y oportunidad creados en el CRM.";
              })}>Registrar en CRM</button>
              <button type="button" className="btn btn-quiet" onClick={() => onNavigate("crm")}>Abrir CRM</button>
            </div>
          ) : null}
          {canWrite ? (
            <FreeSlots />
          ) : null}
          <p className="muted small">«Proponer respuesta» usa el modelo de IA configurado para la empresa y la información autorizada; puede consumir cuota.</p>
        </section>
      ) : null}
    </>
  );
}
