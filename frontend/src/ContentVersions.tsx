// Versiones de contenido de una campaña aprobada: ver, comparar, editar (crea otra versión), verificar,
// enviar a aprobación, aprobar (otra persona) y elegir cuál se usa para producir piezas.
import { useState } from "react";
import { campaigns, describeError, type Artifact, type CampaignDetail, type ContentBundle, type ContentPiece } from "./api";
import { ContentView } from "./Artifacts";
import { useSession } from "./session";

const EVENT_LABEL: Record<string, string> = { creada: "Creada", enviada: "Enviada a aprobación", aprobada: "Aprobada", activada: "Elegida para producir" };

function stateOf(a: Artifact): string {
  if (a.status === "aprobado") return a.active ? "Aprobada · EN PRODUCCIÓN" : "Aprobada";
  if (a.status === "reemplazado") return "Sustituida";
  return a.submitted ? "Pendiente de aprobación" : "Borrador";
}

const pieces = (a: Artifact) => (a.body as ContentBundle).pieces;

/** Campos de texto de una pieza, en el orden en que se comparan. */
function fields(p: ContentPiece | undefined): [string, string][] {
  if (!p) return [];
  return [
    ["Titular", p.headline ?? ""], ["Texto", p.body], ["Llamada a la acción", p.cta],
    ["Hashtags", (p.hashtags ?? []).join(" ")],
    ...(p.slides ?? []).flatMap((s, i): [string, string][] => [[`Lámina ${i + 1} · titular`, s.headline], [`Lámina ${i + 1} · apoyo`, s.body]]),
  ];
}

function Compare({ left, right }: { left: Artifact; right: Artifact }) {
  // Las piezas se emparejan por canal y variante: una versión nueva puede usar otros identificadores.
  const key = (p: ContentPiece) => `${p.channel} · variante ${p.variant}`;
  const keys = [...new Set([...pieces(left), ...pieces(right)].map(key))];
  return (
    <div aria-label="Comparación de versiones">
      {keys.map((k) => {
        const a = fields(pieces(left).find((p) => key(p) === k));
        const b = fields(pieces(right).find((p) => key(p) === k));
        const names = [...new Set([...a, ...b].map(([n]) => n))];
        return (
          <section key={k} className="subpanel">
            <h4>{k}</h4>
            <div className="table-scroll">
              <table>
                <thead><tr><th>Campo</th><th>v{left.version_no}</th><th>v{right.version_no}</th></tr></thead>
                <tbody>
                  {names.map((n) => {
                    const x = a.find(([m]) => m === n)?.[1] ?? "";
                    const y = b.find(([m]) => m === n)?.[1] ?? "";
                    return x || y ? (
                      <tr key={n}>
                        <th scope="row">{n}{x !== y ? <span className="badge"> cambia</span> : null}</th>
                        <td>{x || "—"}</td><td>{y || "—"}</td>
                      </tr>
                    ) : null;
                  })}
                </tbody>
              </table>
            </div>
          </section>
        );
      })}
    </div>
  );
}

function Editor({ base, busy, onSave, onCancel }: { base: Artifact; busy: boolean; onSave: (b: ContentBundle) => void; onCancel: () => void }) {
  const [bundle, setBundle] = useState<ContentBundle>(() => structuredClone(base.body as ContentBundle));
  const change = (id: string, patch: (p: ContentPiece) => ContentPiece) =>
    setBundle((b) => ({ ...b, pieces: b.pieces.map((p) => (p.id === id ? patch(p) : p)) }));
  const area = (label: string, value: string, max: number, rows: number, set: (v: string) => void) => (
    <label>{label}<textarea value={value} rows={rows} maxLength={max} onChange={(e) => set(e.target.value)} /></label>
  );
  return (
    <form onSubmit={(e) => { e.preventDefault(); onSave(bundle); }}>
      <p className="muted small">Parte de la v{base.version_no}. Al guardar se crea una versión nueva; ninguna versión anterior se modifica.</p>
      {bundle.pieces.map((p) => (
        <fieldset key={p.id}>
          <legend>{p.channel} · variante {p.variant}</legend>
          {area("Titular", p.headline ?? "", 160, 2, (v) => change(p.id, (x) => ({ ...x, headline: v || null })))}
          {area("Texto", p.body, 3000, 4, (v) => change(p.id, (x) => ({ ...x, body: v })))}
          {area("Llamada a la acción", p.cta, 160, 1, (v) => change(p.id, (x) => ({ ...x, cta: v })))}
          {(p.slides ?? []).map((s, i) => (
            <div key={s.role}>
              {(["headline", "body"] as const).map((f) => (
                <div key={f}>{area(`Lámina ${i + 1} · ${f === "headline" ? "titular" : "apoyo"}`, s[f], f === "headline" ? 160 : 300, f === "headline" ? 1 : 2,
                  (v) => change(p.id, (x) => ({ ...x, slides: x.slides?.map((o, j) => (j === i ? { ...o, [f]: v } : o)) })))}</div>
              ))}
            </div>
          ))}
          {p.claims.map((c, i) => (
            <div key={i}>{area(`Afirmación declarada ${i + 1} (debe copiar el texto de la pieza)`, c.text, 600, 2,
              (v) => change(p.id, (x) => ({ ...x, claims: x.claims.map((o, j) => (j === i ? { ...o, text: v } : o)) })))}</div>
          ))}
        </fieldset>
      ))}
      <div className="row wrap">
        <button type="submit" className="btn btn-primary" disabled={busy}>Guardar como versión nueva</button>
        <button type="button" className="btn" disabled={busy} onClick={onCancel}>Cancelar</button>
      </div>
    </form>
  );
}

export function ContentVersions({ campaign, items, onItems }: { campaign: CampaignDetail; items: Artifact[]; onItems: (all: Artifact[]) => void }) {
  const { run, tenant } = useSession();
  const role = tenant?.role ?? "viewer";
  const canWrite = ["editor", "approver", "admin", "owner"].includes(role);
  const canApprove = ["approver", "owner"].includes(role);
  const versions = [...items].sort((a, b) => b.version_no - a.version_no);
  const active = versions.find((a) => a.active);
  const latest = versions[0];
  const [selectedId, setSelectedId] = useState("");
  const [compareId, setCompareId] = useState("");
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const selected = versions.find((a) => a.id === selectedId) ?? latest;
  if (!selected || !latest) return null;
  const compared = versions.find((a) => a.id === compareId);
  const passed = selected.latest_check?.result === "PASA";

  async function act(work: () => Promise<{ artifacts: Artifact[] }>, done: string) {
    setBusy(true);
    setMessage(null);
    try {
      onItems((await work()).artifacts);
      setEditing(false);
      setMessage({ tone: "ok", text: done });
    } catch (e) {
      setMessage({ tone: "error", text: describeError(e) });
    } finally {
      setBusy(false);
    }
  }
  const action = (name: "verify" | "submit" | "approve" | "activate", done: string) =>
    void act(() => run((s) => campaigns.contentVersionAction(s, campaign.id, selected.id, name)), done);

  return (
    <article className="panel" aria-labelledby="versions-title">
      <h3 id="versions-title">Versiones de contenido</h3>
      <p>En producción: <strong>{active ? `v${active.version_no}` : "ninguna"}</strong>. Las piezas, reels y programaciones usan solo esa versión.</p>
      {message ? <p className={`notice notice-${message.tone}`} role={message.tone === "error" ? "alert" : "status"}>{message.text}</p> : null}
      <div className="controls">
        <label>Revisar
          <select value={selected.id} onChange={(e) => { setSelectedId(e.target.value); setEditing(false); }}>
            {versions.map((a) => <option key={a.id} value={a.id}>v{a.version_no} · {stateOf(a)}</option>)}
          </select>
        </label>
        <label>Comparar con
          <select value={compareId} onChange={(e) => setCompareId(e.target.value)}>
            <option value="">Sin comparar</option>
            {versions.filter((a) => a.id !== selected.id).map((a) => <option key={a.id} value={a.id}>v{a.version_no} · {stateOf(a)}</option>)}
          </select>
        </label>
      </div>
      <div className="row wrap">
        {canWrite && !editing ? <button type="button" className="btn" disabled={busy} onClick={() => setEditing(true)}>{selected.status === "borrador" ? "Editar" : "Nueva versión de contenido"}</button> : null}
        {canWrite && selected.status === "borrador" ? <button type="button" className="btn" disabled={busy} onClick={() => action("verify", "Verificación comercial ejecutada.")}>Verificar</button> : null}
        {canWrite && selected.status === "borrador" && !selected.submitted ? <button type="button" className="btn btn-primary" disabled={busy || !passed} onClick={() => action("submit", "Enviada a aprobación. La versión en producción no cambia.")}>Enviar a aprobación</button> : null}
        {canApprove && selected.status === "borrador" && selected.submitted ? <button type="button" className="btn btn-primary" disabled={busy} onClick={() => action("approve", "Versión aprobada. Para producir con ella, pulsa «Usar para producir».")}>Aprobar versión</button> : null}
        {canApprove && selected.status === "aprobado" && !selected.active ? <button type="button" className="btn" disabled={busy} onClick={() => action("activate", `La v${selected.version_no} es ahora la versión en producción.`)}>Usar para producir</button> : null}
      </div>
      {selected.history?.length ? (
        <ul className="plain small muted">
          {selected.history.map((h, i) => <li key={i}>{EVENT_LABEL[h.event] ?? h.event} · {new Date(h.at).toLocaleString("es")} · usuario {h.actor.slice(0, 8)}</li>)}
        </ul>
      ) : null}
      {editing ? (
        <Editor key={selected.id} base={selected} busy={busy} onCancel={() => setEditing(false)}
          onSave={(body) => void act(async () => {
            const out = await run((s) => campaigns.newContentVersion(s, campaign.id, body, latest.version_no));
            setSelectedId("");
            return out;
          }, "Versión nueva guardada como borrador y verificada.")} />
      ) : compared ? <Compare left={compared} right={selected} /> : <ContentView a={selected} refs={campaign.kb_refs} />}
    </article>
  );
}
