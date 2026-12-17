import { useMemo, useState } from "react";
import { campaigns, describeError, REEL_TEMPLATE_LABEL, type CampaignDetail, type ShootSheet } from "./api";
import { useSession } from "./session";
import { ShootSheetView, Teleprompter, type PromptTake } from "./ShootSheetView";

/** Fase 16f y 16c: plan semanal de 5 a 7 hojas de rodaje (borradores) y sesión de grabación que junta las tomas
 *  de varios reels que se graban en el mismo lugar. Nada se publica ni se aprueba desde aquí. */
export function WeeklyPlan({ campaign }: { campaign: CampaignDetail }) {
  const { run } = useSession();
  const [count, setCount] = useState(5);
  const [sheets, setSheets] = useState<ShootSheet[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function generate() {
    setBusy(true);
    setError(null);
    try {
      setSheets((await run((s) => campaigns.weeklyPlan(s, campaign.id, count))).sheets);
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel" aria-labelledby="weekly-title">
      <h3 id="weekly-title">Plan semanal de reels</h3>
      <p className="muted">Genera de 5 a 7 hojas de rodaje para la semana con la oferta aprobada. Son borradores: revíselos antes de grabar; nada se publica desde aquí.</p>
      <div className="row">
        <label className="small">
          Reels{" "}
          <select aria-label="Cantidad de reels" value={count} onChange={(e) => setCount(Number(e.target.value))}>
            {[5, 6, 7].map((n) => <option key={n} value={n}>{n}</option>)}
          </select>
        </label>
        <button type="button" className="btn" disabled={busy} onClick={() => void generate()}>{busy ? "Generando…" : "Generar plan semanal"}</button>
      </div>
      {error ? <p className="notice notice-error" role="alert">{error}</p> : null}
      {sheets ? (
        <>
          <ol aria-label="Hojas de rodaje de la semana">
            {sheets.map((sh) => (
              <li key={sh.piece_id}>
                <strong>{REEL_TEMPLATE_LABEL[sh.template ?? ""] ?? sh.template}</strong> · {sh.best_day ?? ""}
                <ShootSheetView sheet={sh} />
              </li>
            ))}
          </ol>
          <RecordingSession sheets={sheets} />
        </>
      ) : null}
    </section>
  );
}

function RecordingSession({ sheets }: { sheets: ShootSheet[] }) {
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const [place, setPlace] = useState("");
  const [prompting, setPrompting] = useState(false);

  // Las tomas de los reels elegidos, agrupadas por encuadre para no cambiar de posición cada vez.
  const session = useMemo(() => {
    const takes: (PromptTake & { reel: string })[] = [];
    for (const sh of sheets) {
      if (!chosen.has(sh.piece_id)) continue;
      const reel = REEL_TEMPLATE_LABEL[sh.template ?? ""] ?? sh.piece_id;
      for (const t of sh.takes) takes.push({ ...t, reel, label: reel });
    }
    const order = [...new Set(takes.map((t) => t.framing))];
    return takes.sort((a, b) => order.indexOf(a.framing) - order.indexOf(b.framing));
  }, [sheets, chosen]);
  const groups = useMemo(() => {
    const map = new Map<string, typeof session>();
    for (const t of session) map.set(t.framing, [...(map.get(t.framing) ?? []), t]);
    return [...map.entries()];
  }, [session]);
  const seconds = session.reduce((n, t) => n + t.seconds, 0);

  function toggle(id: string) {
    setChosen((prev) => { const next = new Set(prev); if (next.has(id)) next.delete(id); else next.add(id); return next; });
  }

  return (
    <section className="subpanel" aria-labelledby="session-title">
      <h4 id="session-title">Sesión de grabación</h4>
      <p className="muted small">Marque los reels que va a grabar en el mismo lugar: se juntan sus tomas, agrupadas por encuadre, para grabarlas de una vez.</p>
      <label className="small">Lugar de la sesión{" "}
        <input type="text" value={place} maxLength={80} placeholder="Ej.: oficina, aula, escritorio" onChange={(e) => setPlace(e.target.value)} />
      </label>
      <ul>
        {sheets.map((sh) => (
          <li key={sh.piece_id}>
            <label className="small">
              <input type="checkbox" checked={chosen.has(sh.piece_id)} onChange={() => toggle(sh.piece_id)} /> {REEL_TEMPLATE_LABEL[sh.template ?? ""] ?? sh.piece_id} ({sh.takes.length} tomas)
            </label>
          </li>
        ))}
      </ul>
      {session.length ? (
        <>
          <p><strong>{place ? `En «${place}»: ` : ""}{session.length} tomas de {chosen.size} reels · unos {seconds} s</strong></p>
          <ol aria-label="Tomas de la sesión">
            {groups.map(([framing, takes]) => (
              <li key={framing}>
                <strong>{framing}</strong>
                <ul>{takes.map((t) => <li key={`${t.reel}-${t.n}`}>{t.reel} · toma {t.n}: «{t.say}»</li>)}</ul>
              </li>
            ))}
          </ol>
          <div className="row"><button type="button" className="btn" onClick={() => setPrompting(true)}>Teleprompter de la sesión</button></div>
          {prompting ? <Teleprompter takes={session} onClose={() => setPrompting(false)} /> : null}
        </>
      ) : <p className="muted small">Marque al menos un reel.</p>}
    </section>
  );
}
