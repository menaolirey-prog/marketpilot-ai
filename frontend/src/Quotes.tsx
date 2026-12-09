// Cotizaciones de una oportunidad: precios del catálogo autorizado, versiones, aprobación por otra persona.
// MarketPilot no envía nada: «Registrar envío» solo anota que una persona la envió por su cuenta.
import { useCallback, useEffect, useState } from "react";
import { describeError, sales, saveBlob, type CatalogItem, type Quote, type QuoteLineIn } from "./api";
import { useSession } from "./session";

const STATUS: Record<Quote["status"], string> = {
  borrador: "Borrador", aprobada: "Aprobada", enviada: "Enviada", aceptada: "Aceptada", rechazada: "Rechazada", reemplazada: "Reemplazada",
};
const STATE_CLASS: Record<Quote["status"], string> = {
  borrador: "state-borrador", aprobada: "state-programada", enviada: "state-programada", aceptada: "state-vigente", rechazada: "state-vencida", reemplazada: "state-sustituida",
};
type Line = { kind: "catalogo" | "manual"; version: string; description: string; quantity: string; price: string };
const emptyLine = (): Line => ({ kind: "catalogo", version: "", description: "", quantity: "1", price: "" });
const money = (v: string, c: string) => `${Number(v).toLocaleString("es", { minimumFractionDigits: 2 })} ${c}`;

export function QuotesPanel({ opportunityId, closed, onChange }: { opportunityId: string; closed: boolean; onChange: () => Promise<void> }) {
  const { run, tenant } = useSession();
  const canWrite = tenant?.role !== "viewer";
  const canApprove = tenant?.role === "approver" || tenant?.role === "owner";
  const [list, setList] = useState<Quote[]>([]);
  const [catalog, setCatalog] = useState<CatalogItem[]>([]);
  const [editing, setEditing] = useState<{ replaces: string | null } | null>(null);
  const [lines, setLines] = useState<Line[]>([emptyLine()]);
  const [currency, setCurrency] = useState("MXN");
  const [tax, setTax] = useState("");
  const [validUntil, setValidUntil] = useState("");
  const [notes, setNotes] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => setList(await run((s) => sales.quotes(s, opportunityId))), [run, opportunityId]);
  useEffect(() => { void load().catch((e: unknown) => setError(describeError(e))); }, [load]);

  const priced = catalog.filter((c) => (c.kind === "product" || c.kind === "service") && c.fields.price_amount && c.fields.price_currency === currency);

  async function act(work: () => Promise<unknown>) {
    setBusy(true); setError("");
    try { await work(); await load(); await onChange(); } catch (e) { setError(describeError(e)); } finally { setBusy(false); }
  }
  async function open(replaces: string | null) {
    setError("");
    try {
      if (!catalog.length) setCatalog(await run((s) => sales.catalog(s)));
      const prev = list.find((q) => q.id === replaces);
      if (prev) {
        setCurrency(prev.currency); setTax(prev.tax_rate ?? ""); setNotes("");
        setLines(prev.items.map((i) => ({ kind: i.kb_version_id ? "catalogo" : "manual", version: i.kb_version_id ?? "", description: i.description, quantity: i.quantity, price: i.unit_price })));
      } else {
        setLines([emptyLine()]);
      }
      setEditing({ replaces });
    } catch (e) { setError(describeError(e)); }
  }
  function patch(i: number, change: Partial<Line>) { setLines((ls) => ls.map((l, n) => (n === i ? { ...l, ...change } : l))); }
  function save() {
    const items: QuoteLineIn[] = lines.map((l) => (l.kind === "catalogo"
      ? { kb_version_id: l.version, quantity: l.quantity }
      : { description: l.description.trim(), unit_price: l.price, quantity: l.quantity }));
    void act(async () => {
      await run((s) => sales.createQuote(s, { opportunity_id: opportunityId, currency, items, tax_rate: tax || null, valid_until: validUntil || null, notes, replaces: editing?.replaces ?? null }));
      setEditing(null);
    });
  }
  const ready = lines.every((l) => (l.kind === "catalogo" ? !!l.version : l.description.trim().length >= 2 && l.price !== "") && Number(l.quantity) > 0);
  const preview = lines.reduce((sum, l) => {
    const price = l.kind === "catalogo" ? Number(priced.find((c) => c.version_id === l.version)?.fields.price_amount ?? 0) : Number(l.price || 0);
    return sum + price * Number(l.quantity || 0);
  }, 0);

  return (
    <div className="quotes">
      <h5>Cotizaciones</h5>
      {error ? <p className="notice notice-error" role="alert">{error}</p> : null}
      {list.length === 0 && !editing ? <p className="muted small">Sin cotizaciones.</p> : null}
      <ul className="quote-list">
        {list.map((q) => (
          <li key={q.id}>
            <span><strong>{q.code}</strong> v{q.version}</span>
            <span className={`badge ${STATE_CLASS[q.status]}`}>{STATUS[q.status]}</span>
            {q.expired ? <span className="badge state-vencida">Vencida</span> : null}
            <span className="num">{money(q.total, q.currency)}</span>
            <span className="muted small">válida hasta {new Date(q.valid_until + "T12:00:00").toLocaleDateString("es")}{q.manual_prices ? " · incluye precios manuales" : ""}</span>
            <span className="row wrap">
              <button type="button" className="btn small" onClick={() => void run((s) => sales.pdf(s, q.id)).then((b) => saveBlob(b, `${q.code}-v${q.version}.pdf`)).catch((e: unknown) => setError(describeError(e)))}>PDF</button>
              {canApprove && q.status === "borrador" && !q.expired ? <button type="button" className="btn small btn-primary" disabled={busy} onClick={() => void act(() => run((s) => sales.approve(s, q.id)))}>Aprobar</button> : null}
              {canWrite && q.status === "aprobada" && !q.expired ? (
                <button type="button" className="btn small" disabled={busy} onClick={() => {
                  const channel = window.prompt("¿Por qué medio la enviaste tú? (correo, whatsapp, en_persona, otro)", "correo")?.trim();
                  if (channel && ["correo", "whatsapp", "en_persona", "otro"].includes(channel)) void act(() => run((s) => sales.sent(s, q.id, channel, "")));
                }}>Registrar envío</button>
              ) : null}
              {canWrite && q.status === "enviada" ? (
                <>
                  <button type="button" className="btn small" disabled={busy} onClick={() => void act(() => run((s) => sales.decision(s, q.id, true, "")))}>Aceptada</button>
                  <button type="button" className="btn small" disabled={busy} onClick={() => void act(() => run((s) => sales.decision(s, q.id, false, window.prompt("Motivo (opcional)") ?? "")))}>Rechazada</button>
                </>
              ) : null}
              {canWrite && !closed && ["borrador", "aprobada", "enviada"].includes(q.status) ? <button type="button" className="btn small" disabled={busy} onClick={() => void open(q.id)}>Nueva versión</button> : null}
            </span>
          </li>
        ))}
      </ul>
      {canWrite && !closed && !editing ? <button type="button" className="btn small" onClick={() => void open(null)}>Nueva cotización</button> : null}
      {editing ? (
        <div className="subpanel quote-editor">
          <p className="small muted">{editing.replaces ? "La nueva versión reemplaza a la anterior." : "Se crea en borrador; la aprueba otra persona antes de enviarla."} Los precios del catálogo vienen de la información autorizada y no se pueden cambiar aquí.</p>
          <div className="row wrap">
            <label className="small">Moneda<input value={currency} maxLength={3} onChange={(e) => setCurrency(e.target.value.toUpperCase())} style={{ width: "5rem" }} /></label>
            <label className="small">Impuesto %<input value={tax} inputMode="decimal" placeholder="sin impuesto" onChange={(e) => setTax(e.target.value)} style={{ width: "7rem" }} /></label>
            <label className="small">Válida hasta<input type="date" value={validUntil} onChange={(e) => setValidUntil(e.target.value)} /></label>
          </div>
          {lines.map((l, i) => (
            <div key={i} className="row wrap quote-line">
              <select value={l.kind} aria-label="Tipo de concepto" onChange={(e) => patch(i, { kind: e.target.value as Line["kind"] })}>
                <option value="catalogo">Catálogo</option><option value="manual">Manual</option>
              </select>
              {l.kind === "catalogo" ? (
                <select value={l.version} aria-label="Producto o servicio" onChange={(e) => patch(i, { version: e.target.value })}>
                  <option value="">{priced.length ? "Elige…" : `Sin productos con precio en ${currency}`}</option>
                  {priced.map((c) => <option key={c.version_id} value={c.version_id}>{c.fields.title} · {money(c.fields.price_amount!, currency)}</option>)}
                </select>
              ) : (
                <>
                  <input value={l.description} maxLength={300} placeholder="Descripción" aria-label="Descripción" onChange={(e) => patch(i, { description: e.target.value })} />
                  <input value={l.price} inputMode="decimal" placeholder="Precio" aria-label="Precio unitario" style={{ width: "7rem" }} onChange={(e) => patch(i, { price: e.target.value })} />
                </>
              )}
              <input value={l.quantity} inputMode="decimal" aria-label="Cantidad" style={{ width: "5rem" }} onChange={(e) => patch(i, { quantity: e.target.value })} />
              {lines.length > 1 ? <button type="button" className="btn small" onClick={() => setLines((ls) => ls.filter((_, n) => n !== i))}>Quitar</button> : null}
            </div>
          ))}
          <div className="row wrap">
            {lines.length < 30 ? <button type="button" className="btn small" onClick={() => setLines((ls) => [...ls, emptyLine()])}>Añadir concepto</button> : null}
            <span className="small">Subtotal estimado: {money(String(preview), currency)} (el servidor calcula el definitivo)</span>
          </div>
          <label className="small">Notas<textarea value={notes} maxLength={2000} rows={2} onChange={(e) => setNotes(e.target.value)} /></label>
          <div className="row">
            <button type="button" className="btn btn-primary" disabled={busy || !ready} onClick={save}>Guardar borrador</button>
            <button type="button" className="btn" onClick={() => setEditing(null)}>Cancelar</button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
