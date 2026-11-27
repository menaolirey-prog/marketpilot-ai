import { useCallback, useEffect, useState, type FormEvent } from "react";
import { ApiError, describeError, kb, type KbEntry, type KbEvent, type KbFields, type KbVersion } from "./api";
import { Loading, StateMessage } from "./components";
import { ErrorState } from "./Screens";
import { Icon } from "./icons";
import { useSession } from "./session";

type Kind = "business_profile" | "product" | "service";

const DERIVED_LABEL: Record<string, string> = {
  borrador: "Borrador",
  en_revision: "En revisión",
  vigente: "Vigente",
  programada: "Programada",
  vencida: "Vencida",
  sustituida: "Sustituida",
  demo: "Demostración",
};

const ACTION_LABEL: Record<string, string> = {
  CREATED: "Creado",
  VERSION_CREATED: "Nueva versión",
  EDITED: "Editado",
  EVIDENCE_ADDED: "Evidencia añadida",
  EVIDENCE_REMOVED: "Evidencia retirada",
  SUBMITTED: "Enviado a aprobación",
  APPROVED: "Aprobado",
  REJECTED: "Rechazado",
  REVOKED: "Revocado",
  SUPERSEDED: "Sustituido por una versión nueva",
};

const EVIDENCE_LABEL: Record<string, string> = {
  documento: "Documento",
  url: "URL",
  declaracion_firmada: "Declaración firmada",
  otro: "Otro (no cuenta como evidencia)",
};

export function StatusBadge({ derived }: { derived: string }) {
  return <span className={`badge state-${derived}`}>{DERIVED_LABEL[derived] ?? derived}</span>;
}

// ------------------------------------------------------------------ utilidades de formulario
export const emptyFields = (): KbFields => ({
  title: "",
  description: "",
  target_audience: "",
  value_proposition: "",
  tone: "",
  authorized_links: [],
  commercial_restrictions: [],
  features: [],
  conditions: "",
  price_amount: null,
  price_currency: null,
  key_dates: [],
  valid_from: null,
  valid_until: null,
  review_due_at: null,
});

const lines = (text: string): string[] =>
  text
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
const toInput = (iso: string | null): string => (iso ? iso.slice(0, 10) : "");
const fromInput = (d: string, endOfDay: boolean): string | null => (d ? `${d}T${endOfDay ? "23:59:59" : "00:00:00"}Z` : null);
const money = (f: KbFields): string => (f.price_amount ? `${f.price_amount} ${f.price_currency ?? ""}` : "—");
const day = (iso: string | null): string => (iso ? new Date(iso).toLocaleDateString("es") : "—");

function FieldsForm({
  kind,
  initial,
  busy,
  submitLabel,
  onSubmit,
  onCancel,
}: {
  kind: Kind;
  initial: KbFields;
  busy: boolean;
  submitLabel: string;
  onSubmit: (fields: KbFields) => void;
  onCancel?: () => void;
}) {
  const [f, setF] = useState(initial);
  const [dates, setDates] = useState(initial.key_dates.map((d) => `${d.label} | ${d.date}`).join("\n"));
  const isProfile = kind === "business_profile";
  const set = <K extends keyof KbFields>(key: K, value: KbFields[K]) => setF((prev) => ({ ...prev, [key]: value }));

  function submit(event: FormEvent) {
    event.preventDefault();
    const key_dates = lines(dates).map((l) => {
      const [label = "", date = ""] = l.split("|").map((x) => x.trim());
      return { label, date };
    });
    const hasPrice = Boolean(f.price_amount);
    onSubmit({
      ...f,
      price_amount: hasPrice ? f.price_amount : null,
      price_currency: hasPrice ? (f.price_currency || "USD").toUpperCase() : null,
      key_dates: isProfile ? [] : key_dates,
    });
  }

  return (
    <form className="panel form" onSubmit={submit}>
      <fieldset className="group">
      <legend>{isProfile ? "Empresa" : "Identificación"}</legend>
      <label>
        {isProfile ? "Nombre comercial" : "Nombre"}
        <input value={f.title} onChange={(e) => set("title", e.target.value)} required maxLength={200} />
      </label>
      <label>
        Descripción
        <textarea value={f.description} onChange={(e) => set("description", e.target.value)} rows={3} maxLength={5000} />
      </label>
      </fieldset>
      <fieldset className="group">
      <legend>{isProfile ? "Audiencia y mensaje" : "Oferta y condiciones"}</legend>
      {isProfile ? (
        <>
          <label>
            Público objetivo
            <textarea value={f.target_audience} onChange={(e) => set("target_audience", e.target.value)} rows={2} maxLength={2000} />
          </label>
          <label>
            Propuesta de valor
            <textarea value={f.value_proposition} onChange={(e) => set("value_proposition", e.target.value)} rows={2} maxLength={2000} />
          </label>
          <label>
            Tono de comunicación
            <input value={f.tone} onChange={(e) => set("tone", e.target.value)} maxLength={500} />
          </label>
        </>
      ) : (
        <>
          <label>
            Características (una por línea)
            <textarea value={f.features.join("\n")} onChange={(e) => set("features", lines(e.target.value))} rows={3} />
          </label>
          <label>
            Condiciones
            <textarea value={f.conditions} onChange={(e) => set("conditions", e.target.value)} rows={2} maxLength={3000} />
          </label>
          <div className="row">
            <label>
              Precio
              <input
                value={f.price_amount ?? ""}
                onChange={(e) => set("price_amount", e.target.value.trim() === "" ? null : e.target.value.trim())}
                inputMode="decimal"
                placeholder="0.00"
              />
            </label>
            <label>
              Moneda
              <input
                value={f.price_currency ?? ""}
                onChange={(e) => set("price_currency", e.target.value.toUpperCase().slice(0, 3) || null)}
                maxLength={3}
                placeholder="USD"
              />
            </label>
          </div>
          <label>
            Fechas relevantes (una por línea: «etiqueta | AAAA-MM-DD»)
            <textarea value={dates} onChange={(e) => setDates(e.target.value)} rows={2} />
          </label>
        </>
      )}
      </fieldset>
      {isProfile ? (
      <fieldset className="group">
      <legend>Enlaces y restricciones comerciales</legend>
          <label>
            Enlaces autorizados (uno por línea)
            <textarea
              value={f.authorized_links.join("\n")}
              onChange={(e) => set("authorized_links", lines(e.target.value))}
              rows={2}
              placeholder="https://…"
            />
          </label>
          <label>
            Restricciones comerciales (una por línea)
            <textarea
              value={f.commercial_restrictions.join("\n")}
              onChange={(e) => set("commercial_restrictions", lines(e.target.value))}
              rows={3}
            />
          </label>
      </fieldset>
      ) : null}
      <fieldset className="group">
      <legend>Vigencia</legend>
      <div className="row">
        <label>
          Vigente desde
          <input type="date" value={toInput(f.valid_from)} onChange={(e) => set("valid_from", fromInput(e.target.value, false))} />
        </label>
        {isProfile ? null : (
          <>
            <label>
              Vigente hasta
              <input type="date" value={toInput(f.valid_until)} onChange={(e) => set("valid_until", fromInput(e.target.value, true))} />
            </label>
            <label>
              Revisar antes de
              <input type="date" value={toInput(f.review_due_at)} onChange={(e) => set("review_due_at", fromInput(e.target.value, true))} />
            </label>
          </>
        )}
      </div>
      </fieldset>
      <div className="row">
        <button type="submit" className="btn btn-primary" disabled={busy}>
          {busy ? "Guardando…" : submitLabel}
        </button>
        {onCancel ? (
          <button type="button" className="btn" onClick={onCancel}>
            Cancelar
          </button>
        ) : null}
      </div>
    </form>
  );
}

// ------------------------------------------------------------------ detalle de un registro
function EntryDetail({ entryId, kind, onChanged }: { entryId: string; kind: Kind; onChanged?: () => void }) {
  const { run, me, tenant } = useSession();
  const role = tenant?.role ?? "viewer";
  const canWrite = ["editor", "approver", "admin", "owner"].includes(role);
  const canApprove = ["approver", "owner"].includes(role);
  const [entry, setEntry] = useState<KbEntry | null>(null);
  const [events, setEvents] = useState<KbEvent[]>([]);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [pendingNote, setPendingNote] = useState<"reject" | "revoke" | null>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const e = await run((s) => kb.entry(s, entryId));
      setEntry(e);
      setSelected((cur) => (cur && e.versions?.some((v) => v.id === cur) ? cur : (e.latest?.id ?? null)));
      if (canWrite) setEvents(await run((s) => kb.history(s, entryId)));
      setError(null);
    } catch (e) {
      setError(e);
    }
  }, [run, entryId, canWrite]);

  useEffect(() => {
    setEntry(null);
    void load();
  }, [load]);

  async function act(task: () => Promise<unknown>, success: string) {
    setBusy(true);
    setNotice(null);
    try {
      await task();
      setNotice({ tone: "ok", text: success });
      setEditing(false);
      setPendingNote(null);
      setNote("");
      setSelected(null); // tras cambiar, se muestra la versión más reciente
      await load();
      onChanged?.();
    } catch (e) {
      setNotice({ tone: "error", text: describeError(e) });
      if (e instanceof ApiError && ["stale_revision", "invalid_state", "conflict", "open_version_exists"].includes(e.code)) await load();
    } finally {
      setBusy(false);
    }
  }

  if (error) return <ErrorState error={error} />;
  if (!entry || !entry.latest) return <Loading label="Cargando registro…" />;
  const latest = entry.latest;
  const version: KbVersion = entry.versions?.find((v) => v.id === selected) ?? latest;
  const isLatest = version.id === latest.id;
  const conflict =
    me?.user_id !== undefined &&
    [version.created_by, version.last_edited_by, version.submitted_by].includes(me.user_id);
  const draft = version.derived === "borrador";

  return (
    <div className="detail">
      <header className="page-head">
        <div>
          <h3>{latest.fields.title}</h3>
          <p className="muted">
            Versión {latest.version_no} · <StatusBadge derived={latest.derived} />
            {entry.authorized && entry.authorized.id !== latest.id ? (
              <>
                {" "}
                · Vigente: versión {entry.authorized.version_no} ({money(entry.authorized.fields)})
              </>
            ) : null}
          </p>
        </div>
        {canWrite && isLatest && !editing && latest.derived !== "en_revision" ? (
          <button type="button" className="btn" onClick={() => setEditing(true)}>
            {latest.derived === "borrador" ? "Editar borrador" : "Editar (crea una versión nueva)"}
          </button>
        ) : null}
      </header>
      {notice ? (
        <p className={`notice notice-${notice.tone}`} role={notice.tone === "error" ? "alert" : "status"}>
          {notice.text}
        </p>
      ) : null}
      {editing ? (
        <FieldsForm
          kind={kind}
          initial={latest.fields}
          busy={busy}
          submitLabel={latest.derived === "borrador" ? "Guardar borrador" : "Crear versión pendiente"}
          onSubmit={(fields) => void act(() => run((s) => kb.edit(s, entryId, fields, latest.derived === "borrador" ? latest.rev : undefined)), "Cambios guardados.")}
          onCancel={() => setEditing(false)}
        />
      ) : null}

      {entry.versions && entry.versions.length > 1 ? (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th scope="col">Versión</th>
                <th scope="col">Estado</th>
                <th scope="col">Precio</th>
                <th scope="col">Vigencia</th>
              </tr>
            </thead>
            <tbody>
              {entry.versions.map((v) => (
                <tr key={v.id} className={v.id === version.id ? "row-selected" : ""}>
                  <td>
                    <button type="button" className="link" onClick={() => setSelected(v.id)}>
                      v{v.version_no}
                    </button>
                  </td>
                  <td>
                    <StatusBadge derived={v.derived} />
                  </td>
                  <td>{money(v.fields)}</td>
                  <td>
                    {day(v.fields.valid_from)} → {day(v.fields.valid_until)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}

      <article className="panel">
        <h3>
          Versión {version.version_no} <StatusBadge derived={version.derived} />
        </h3>
        {version.fields.description ? <p>{version.fields.description}</p> : null}
        <dl className="facts">
          {kind === "business_profile" ? (
            <>
              <dt>Público objetivo</dt>
              <dd>{version.fields.target_audience || "—"}</dd>
              <dt>Propuesta de valor</dt>
              <dd>{version.fields.value_proposition || "—"}</dd>
              <dt>Tono</dt>
              <dd>{version.fields.tone || "—"}</dd>
              <dt>Enlaces autorizados</dt>
              <dd>{version.fields.authorized_links.join(", ") || "—"}</dd>
              <dt>Restricciones comerciales</dt>
              <dd>{version.fields.commercial_restrictions.join(" · ") || "—"}</dd>
            </>
          ) : (
            <>
              <dt>Precio</dt>
              <dd>{money(version.fields)}</dd>
              <dt>Características</dt>
              <dd>{version.fields.features.join(" · ") || "—"}</dd>
              <dt>Condiciones</dt>
              <dd>{version.fields.conditions || "—"}</dd>
              <dt>Fechas relevantes</dt>
              <dd>{version.fields.key_dates.map((d) => `${d.label}: ${d.date}`).join(" · ") || "—"}</dd>
            </>
          )}
          <dt>Vigencia</dt>
          <dd>
            {day(version.fields.valid_from)} → {day(version.fields.valid_until)}
            {version.fields.review_due_at ? ` · revisar antes del ${day(version.fields.review_due_at)}` : ""}
          </dd>
          {version.review_note ? (
            <>
              <dt>Nota de revisión</dt>
              <dd>{version.review_note}</dd>
            </>
          ) : null}
        </dl>
      </article>

      {version.evidence ? (
        <EvidencePanel entry={entry} version={version} editable={canWrite && draft} onAct={act} />
      ) : null}

      <div className="row actions-bar">
        {canWrite && draft && isLatest ? (
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy}
            onClick={() => void act(() => run((s) => kb.submit(s, entryId, version.id, version.rev)), "Enviado a aprobación.")}
          >
            Enviar a aprobación
          </button>
        ) : null}
        {canApprove && version.derived === "en_revision" ? (
          <>
            <button
              type="button"
              className="btn btn-primary"
              disabled={busy || conflict}
              title={conflict ? "Creaste, editaste o enviaste esta versión: debe aprobarla otra persona." : undefined}
              onClick={() => void act(() => run((s) => kb.approve(s, entryId, version.id, version.rev)), "Versión aprobada.")}
            >
              Aprobar
            </button>
            <button type="button" className="btn btn-danger" disabled={busy} onClick={() => setPendingNote("reject")}>
              Rechazar
            </button>
            {conflict ? <span className="muted">Participaste en esta versión: la debe aprobar otra persona.</span> : null}
          </>
        ) : null}
        {canApprove && (version.derived === "vigente" || version.derived === "vencida" || version.derived === "programada") && version.status === "APROBADO" && isLatest ? (
          <button type="button" className="btn btn-danger" disabled={busy} onClick={() => setPendingNote("revoke")}>
            Revocar aprobación
          </button>
        ) : null}
      </div>
      {pendingNote ? (
        <form
          className="panel form"
          onSubmit={(e) => {
            e.preventDefault();
            void act(
              () =>
                pendingNote === "reject"
                  ? run((s) => kb.reject(s, entryId, version.id, version.rev, note.trim()))
                  : run((s) => kb.revoke(s, entryId, version.id, note.trim())),
              pendingNote === "reject" ? "Versión rechazada: vuelve a ser borrador." : "Aprobación revocada.",
            );
          }}
        >
          <label>
            {pendingNote === "reject" ? "Motivo del rechazo" : "Motivo de la revocación"}
            <textarea value={note} onChange={(e) => setNote(e.target.value)} rows={2} required maxLength={2000} />
          </label>
          <div className="row">
            <button type="submit" className="btn btn-danger" disabled={busy || !note.trim()}>
              Confirmar
            </button>
            <button type="button" className="btn" onClick={() => setPendingNote(null)}>
              Cancelar
            </button>
          </div>
        </form>
      ) : null}

      {canWrite && events.length ? (
        <article className="panel">
          <h3>Historial</h3>
          <ol className="timeline">
            {events.map((ev) => (
              <li key={ev.id}>
                <strong>{ACTION_LABEL[ev.action] ?? ev.action}</strong>
                <span className="muted">
                  {" "}
                  · {new Date(ev.at).toLocaleString("es")} · {ev.actor === "system" ? "sistema" : `usuario ${ev.actor.slice(5, 13)}`}
                </span>
                {ev.note && ev.action !== "EVIDENCE_ADDED" && ev.action !== "EVIDENCE_REMOVED" ? <div>{ev.note}</div> : null}
              </li>
            ))}
          </ol>
        </article>
      ) : null}
    </div>
  );
}

function EvidencePanel({
  entry,
  version,
  editable,
  onAct,
}: {
  entry: KbEntry;
  version: KbVersion;
  editable: boolean;
  onAct: (task: () => Promise<unknown>, success: string) => Promise<void>;
}) {
  const { run } = useSession();
  const [type, setType] = useState("documento");
  const [reference, setReference] = useState("");
  const [capturedAt, setCapturedAt] = useState("");
  const [checksum, setChecksum] = useState("");
  const [note, setNote] = useState("");
  const evidence = version.evidence ?? [];

  function add(event: FormEvent) {
    event.preventDefault();
    void onAct(
      () =>
        run((s) =>
          kb.addEvidence(s, entry.id, version.id, {
            evidence_type: type,
            reference: reference.trim(),
            captured_at: type === "url" && capturedAt ? `${capturedAt}T00:00:00Z` : null,
            checksum: type === "url" && checksum.trim() ? checksum.trim().toLowerCase() : null,
            note: note.trim() || null,
          }),
        ),
      "Evidencia registrada.",
    ).then(() => {
      setReference("");
      setChecksum("");
      setNote("");
    });
  }

  return (
    <article className="panel">
      <h3>Fuentes y evidencias</h3>
      {evidence.length === 0 ? <p className="muted">Sin evidencias registradas. La aprobación exige al menos una verificable.</p> : null}
      <ul className="plain">
        {evidence.map((e) => (
          <li key={e.id}>
            <strong>{EVIDENCE_LABEL[e.evidence_type] ?? e.evidence_type}</strong>: {e.reference}
            {e.captured_at ? ` · capturada ${day(e.captured_at)}` : ""}
            {e.note ? ` · ${e.note}` : ""}
            {editable ? (
              <>
                {" "}
                <button
                  type="button"
                  className="link"
                  onClick={() => void onAct(() => run((s) => kb.removeEvidence(s, entry.id, version.id, e.id)), "Evidencia retirada.")}
                >
                  Quitar
                </button>
              </>
            ) : null}
          </li>
        ))}
      </ul>
      {editable ? (
        <form className="form" onSubmit={add}>
          <div className="row">
            <label>
              Tipo
              <select value={type} onChange={(e) => setType(e.target.value)}>
                {Object.entries(EVIDENCE_LABEL).map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            <label className="grow">
              Referencia
              <input value={reference} onChange={(e) => setReference(e.target.value)} required maxLength={2000} placeholder={type === "url" ? "https://…" : "Identificador o título"} />
            </label>
          </div>
          {type === "url" ? (
            <div className="row">
              <label>
                Fecha de captura
                <input type="date" value={capturedAt} onChange={(e) => setCapturedAt(e.target.value)} />
              </label>
              <label className="grow">
                Huella SHA-256
                <input value={checksum} onChange={(e) => setChecksum(e.target.value)} maxLength={64} placeholder="64 caracteres hexadecimales" />
              </label>
            </div>
          ) : null}
          {type === "declaracion_firmada" ? (
            <label>
              Responsable que firma
              <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={2000} />
            </label>
          ) : null}
          <button type="submit" className="btn">
            Añadir evidencia
          </button>
        </form>
      ) : null}
    </article>
  );
}

// ------------------------------------------------------------------ perfil empresarial
export function ProfileView() {
  const { run, tenant } = useSession();
  const canWrite = ["editor", "approver", "admin", "owner"].includes(tenant?.role ?? "viewer");
  const [entry, setEntry] = useState<KbEntry | null | undefined>(undefined);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setEntry(await run((s) => kb.profile(s)));
      setError(null);
    } catch (e) {
      setError(e);
    }
  }, [run]);
  useEffect(() => {
    setEntry(undefined);
    void load();
  }, [load, tenant?.id]);

  if (error) return <ErrorState error={error} />;
  if (entry === undefined) return <Loading label="Cargando información empresarial…" />;
  return (
    <section aria-labelledby="prof-title">
      <header className="page-head">
        <div>
          <h2 id="prof-title">Información empresarial</h2>
          <p className="muted">Perfil de la empresa que usarán los agentes una vez aprobado y vigente.</p>
        </div>
      </header>
      {entry === null ? (
        canWrite ? (
          <>
            <StateMessage title="Aún no hay perfil">Crea el perfil como borrador; otra persona deberá aprobarlo.</StateMessage>
            {notice ? <p className="notice notice-error">{notice}</p> : null}
            <FieldsForm
              kind="business_profile"
              initial={emptyFields()}
              busy={busy}
              submitLabel="Crear borrador del perfil"
              onSubmit={(fields) => {
                setBusy(true);
                run((s) => kb.putProfile(s, fields))
                  .then(() => load())
                  .catch((e: unknown) => setNotice(describeError(e)))
                  .finally(() => setBusy(false));
              }}
            />
          </>
        ) : (
          <StateMessage title="Sin información aprobada">Todavía no hay un perfil aprobado para esta empresa.</StateMessage>
        )
      ) : (
        <EntryDetail entryId={entry.id} kind="business_profile" />
      )}
    </section>
  );
}

// ------------------------------------------------------------------ catálogo
export function CatalogView() {
  const { run, tenant } = useSession();
  const [query, setQuery] = useState("");
  const [kindFilter, setKindFilter] = useState("");
  const canWrite = ["editor", "approver", "admin", "owner"].includes(tenant?.role ?? "viewer");
  const [entries, setEntries] = useState<KbEntry[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [creating, setCreating] = useState<Kind | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setEntries(await run((s) => kb.entries(s)));
      setError(null);
    } catch (e) {
      setError(e);
    }
  }, [run]);
  useEffect(() => {
    setEntries(null);
    setOpen(null);
    void load();
  }, [load, tenant?.id]);

  if (error) return <ErrorState error={error} />;
  if (!entries) return <Loading label="Cargando el catálogo…" />;
  if (open) {
    return (
      <section aria-label="Detalle del registro">
        <button type="button" className="btn btn-quiet" onClick={() => setOpen(null)}>
          <Icon name="back" /> Volver al catálogo
        </button>
        <EntryDetail key={open} entryId={open} kind={entries.find((e) => e.id === open)?.kind === "service" ? "service" : "product"} onChanged={() => void load()} />
      </section>
    );
  }
  const needle = query.trim().toLocaleLowerCase("es");
  const shown = entries.filter(
    (e) => (!kindFilter || e.kind === kindFilter) && (!needle || (e.latest?.fields.title ?? "").toLocaleLowerCase("es").includes(needle)),
  );
  return (
    <section aria-labelledby="cat-title">
      <header className="page-head">
        <div>
          <h2 id="cat-title">Productos y servicios</h2>
          <p className="muted">{canWrite ? "Borradores, en revisión y vigentes." : "Información aprobada y vigente."}</p>
        </div>
        {canWrite ? (
          <div className="row">
            <button type="button" className="btn btn-primary" onClick={() => setCreating("product")}>
              Nuevo producto
            </button>
            <button type="button" className="btn" onClick={() => setCreating("service")}>
              Nuevo servicio
            </button>
          </div>
        ) : null}
      </header>
      {creating ? (
        <>
          {notice ? <p className="notice notice-error">{notice}</p> : null}
          <FieldsForm
            kind={creating}
            initial={emptyFields()}
            busy={busy}
            submitLabel="Crear borrador"
            onCancel={() => setCreating(null)}
            onSubmit={(fields) => {
              setBusy(true);
              setNotice(null);
              run((s) => kb.create(s, creating, fields))
                .then((created) => {
                  setCreating(null);
                  setOpen(created.id);
                  return load();
                })
                .catch((e: unknown) => setNotice(describeError(e)))
                .finally(() => setBusy(false));
            }}
          />
        </>
      ) : null}
      {entries.length === 0 ? (
        <StateMessage title="Catálogo vacío">
          {canWrite ? "Crea el primer producto o servicio para empezar." : "Todavía no hay productos o servicios aprobados."}
        </StateMessage>
      ) : (
        <>
        <div className="toolbar">
          <label className="search">
            <span className="sr-only">Buscar en el catálogo</span>
            <Icon name="search" size={16} />
            <input type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Buscar por nombre" />
          </label>
          <select aria-label="Filtrar por tipo" value={kindFilter} onChange={(e) => setKindFilter(e.target.value)}>
            <option value="">Productos y servicios</option>
            <option value="product">Solo productos</option>
            <option value="service">Solo servicios</option>
          </select>
          <span className="muted small" role="status">{shown.length} de {entries.length}</span>
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th scope="col">Nombre</th>
                <th scope="col">Tipo</th>
                <th scope="col">Estado</th>
                <th scope="col">Precio vigente</th>
                <th scope="col">Vigencia</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((e) => (
                <tr key={e.id} className={open === e.id ? "row-selected" : ""}>
                  <td>
                    <button type="button" className="link" onClick={() => setOpen(open === e.id ? null : e.id)}>
                      {e.latest?.fields.title}
                    </button>
                  </td>
                  <td>{e.kind === "service" ? "Servicio" : "Producto"}</td>
                  <td>
                    {e.authorized && e.latest && e.authorized.id !== e.latest.id ? (
                      <>
                        <StatusBadge derived={e.authorized.derived} /> <span className="muted">+ nueva versión:</span> <StatusBadge derived={e.latest.derived} />
                      </>
                    ) : e.latest ? (
                      <StatusBadge derived={e.latest.derived} />
                    ) : null}
                  </td>
                  <td>{e.authorized ? money(e.authorized.fields) : "—"}</td>
                  <td>
                    {e.authorized ? `${day(e.authorized.fields.valid_from)} → ${day(e.authorized.fields.valid_until)}` : "Sin información vigente"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        </>
      )}
    </section>
  );
}

// ------------------------------------------------------------------ bandeja de aprobaciones
export function ApprovalsView() {
  const { run, tenant } = useSession();
  const [entries, setEntries] = useState<KbEntry[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [open, setOpen] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setEntries(await run((s) => kb.approvals(s)));
      setError(null);
    } catch (e) {
      setError(e);
    }
  }, [run]);
  useEffect(() => {
    setEntries(null);
    setOpen(null);
    void load();
  }, [load, tenant?.id]);

  if (error) return <ErrorState error={error} />;
  if (!entries) return <Loading label="Cargando la bandeja…" />;
  return (
    <section aria-labelledby="apr-title">
      <header className="page-head">
        <div>
          <h2 id="apr-title">Aprobaciones pendientes</h2>
          <p className="muted">Revisa la evidencia antes de aprobar. Quien creó, editó o envió una versión no puede aprobarla.</p>
        </div>
      </header>
      {entries.length === 0 ? (
        <StateMessage title="Nada pendiente">No hay versiones esperando aprobación.</StateMessage>
      ) : (
        <ul className="tenant-list">
          {entries.map((e) => (
            <li key={e.id}>
              <button type="button" className="tenant-card" onClick={() => setOpen(open === e.id ? null : e.id)}>
                <span className="tenant-name">{e.latest?.fields.title}</span>
                <span className="tenant-meta">
                  <span className="badge">{e.kind === "business_profile" ? "Perfil" : e.kind === "service" ? "Servicio" : "Producto"}</span>
                  {e.latest ? <StatusBadge derived={e.latest.derived} /> : null}
                  <span className="muted">
                    {e.latest ? money(e.latest.fields) : ""} · {e.latest?.evidence?.length ?? 0} evidencia(s)
                  </span>
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {open ? (
        <EntryDetail
          key={open}
          entryId={open}
          kind={(entries.find((e) => e.id === open)?.kind as Kind | undefined) ?? "product"}
          onChanged={() => void load()}
        />
      ) : null}
    </section>
  );
}
