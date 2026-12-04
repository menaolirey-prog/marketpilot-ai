// Horarios realmente libres en la agenda interna de quien atiende, para proponerlos en la conversación.
// Solo se copian: no se envía nada ni se reserva hasta que una persona agenda la cita.
import { useState } from "react";
import { describeError, slotsApi } from "./api";
import { useSession } from "./session";

export function FreeSlots() {
  const { run } = useSession();
  const [slots, setSlots] = useState<string[] | null>(null);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(false);
  const fmt = (iso: string) => new Date(iso).toLocaleString("es", { weekday: "long", day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" });

  async function load() {
    setError(""); setCopied(false);
    try {
      const offset = -new Date().getTimezoneOffset();
      setSlots((await run((s) => slotsApi(s, offset))).slots.slice(0, 6));
    } catch (e) { setError(describeError(e)); }
  }
  const text = slots?.length ? `Tengo estos horarios disponibles: ${slots.slice(0, 3).map(fmt).join("; ")}. ¿Cuál le conviene?` : "";
  return (
    <div className="subpanel">
      <button type="button" className="btn small" onClick={() => void load()}>Ver mis horarios libres</button>
      {error ? <p className="notice notice-error">{error}</p> : null}
      {slots ? (
        slots.length ? (
          <>
            <ul className="small">{slots.map((s) => <li key={s}>{fmt(s)}</li>)}</ul>
            <p className="small">{text}</p>
            <button type="button" className="btn small" onClick={() => void navigator.clipboard.writeText(text).then(() => setCopied(true))}>{copied ? "Copiado" : "Copiar propuesta"}</button>
            <p className="muted small">Al confirmar el cliente, agenda la cita en Agenda.</p>
          </>
        ) : <p className="muted small">No hay huecos libres en los próximos 7 días laborables.</p>
      ) : null}
    </div>
  );
}
