// Importación de contactos desde CSV: primero se revisa (sin guardar), luego se confirma. Nunca duplica.
import { useState, type ChangeEvent } from "react";
import { crmImport, describeError, type ImportResult } from "./api";
import { useSession } from "./session";

const STATUS: Record<string, string> = { nuevo: "Se creará", ya_existe: "Ya existe en el CRM", duplicado_en_archivo: "Repetido en el archivo", error: "Con error" };

export function CrmImport({ onDone }: { onDone: () => Promise<void> }) {
  const { run } = useSession();
  const [csv, setCsv] = useState("");
  const [result, setResult] = useState<ImportResult | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function pick(e: ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    setResult(null); setError("");
    if (!file) return;
    if (file.size > 300_000) { setError("El archivo supera 300 KB."); return; }
    setCsv(await file.text());
  }
  async function send(dry: boolean) {
    setBusy(true); setError("");
    try {
      const r = await run((s) => crmImport(s, csv, dry));
      setResult(r);
      if (!dry) { setCsv(""); await onDone(); }
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(false);
    }
  }
  const creatable = result?.dry_run ? result.summary.nuevo ?? 0 : 0;
  return (
    <section className="panel">
      <h3>Importar contactos (CSV)</h3>
      <p className="muted small">Columnas reconocidas: nombre, telefono, correo, organizacion, consentimiento (desconocido, otorgado o rechazado). Separador coma o punto y coma. Primero se revisa sin guardar; los contactos repetidos (mismo teléfono o correo) no se crean.</p>
      <div className="row wrap">
        <input type="file" accept=".csv,text/csv" onChange={(e) => void pick(e)} aria-label="Archivo CSV" />
        <button type="button" className="btn" disabled={!csv || busy} onClick={() => void send(true)}>Revisar</button>
        {creatable ? <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void send(false)}>Crear {creatable} contactos</button> : null}
      </div>
      {error ? <p className="notice notice-error" role="alert">{error}</p> : null}
      {result ? (
        <div role="status">
          <p className="small">
            {result.dry_run ? "Revisión (nada guardado): " : `Creados: ${result.created}. `}
            {Object.entries(result.summary).map(([k, n]) => `${STATUS[k] ?? k}: ${n}`).join(" · ")}
            {result.unknown_columns.length ? ` · Columnas ignoradas: ${result.unknown_columns.join(", ")}` : ""}
          </p>
          {result.rows.some((r) => r.status !== "nuevo") ? (
            <ul className="small">{result.rows.filter((r) => r.status !== "nuevo").map((r) => <li key={r.line}>Fila {r.line}: {STATUS[r.status]}{r.name ? ` (${r.name})` : ""}{r.error ? ` — ${r.error}` : ""}</li>)}</ul>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
