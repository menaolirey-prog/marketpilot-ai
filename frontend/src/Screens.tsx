import { useCallback, useEffect, useState, type FormEvent } from "react";
import { ApiError, api, describeError, type Member, type Workspace } from "./api";
import { Loading, PERMISSION_LABEL, ROLE_LABEL, RoleBadge, StateMessage } from "./components";
import { useSession } from "./session";

// ------------------------------------------------------------------ selección de empresa
export function TenantPicker() {
  const { me, selectTenant } = useSession();
  if (!me) return null;
  if (me.tenants.length === 0) {
    return (
      <StateMessage title="Sin empresas asignadas">
        Tu cuenta existe, pero todavía no perteneces a ninguna empresa. Pide a un administrador que te incorpore.
      </StateMessage>
    );
  }
  return (
    <section aria-labelledby="pick-title">
      <h2 id="pick-title">Elige una empresa</h2>
      <ul className="tenant-list">
        {me.tenants.map((t) => (
          <li key={t.id}>
            <button type="button" className="tenant-card" disabled={!t.selectable} onClick={() => selectTenant(t.id)}>
              <span className="tenant-name">{t.name}</span>
              <span className="tenant-meta">
                <RoleBadge role={t.role} />
                {t.selectable ? null : <span className="badge badge-muted">{t.status === "archived" ? "Archivada" : "Suspendida"}</span>}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

// ------------------------------------------------------------------ espacio de trabajo
export function WorkspaceView({ onOpenMembers }: { onOpenMembers: () => void }) {
  const { run, tenant } = useSession();
  const [data, setData] = useState<Workspace | null>(null);
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    let cancelled = false;
    setData(null);
    setError(null);
    run((s) => api.workspace(s))
      .then((w) => !cancelled && setData(w))
      .catch((e: unknown) => !cancelled && setError(e));
    return () => {
      cancelled = true;
    };
  }, [run, tenant?.id]);

  if (error) return <ErrorState error={error} />;
  if (!data) return <Loading label="Cargando el espacio de trabajo…" />;
  const canManage = data.permissions.includes("members_manage");
  return (
    <section aria-labelledby="ws-title">
      <header className="page-head">
        <div>
          <h2 id="ws-title">{data.name}</h2>
          <p className="muted">
            {data.slug} {data.is_demo ? <span className="badge badge-muted">Demostración</span> : null}
          </p>
        </div>
        <RoleBadge role={data.role} />
      </header>
      <div className="grid">
        <article className="panel">
          <h3>Tu acceso</h3>
          <ul className="plain">
            {data.permissions.map((p) => (
              <li key={p}>{PERMISSION_LABEL[p] ?? p}</li>
            ))}
          </ul>
        </article>
        <article className="panel">
          <h3>Base de conocimiento de negocio</h3>
          <p className="muted">Perfil de la empresa, productos y servicios con evidencia y aprobación.</p>
        </article>
        {canManage ? (
          <article className="panel">
            <h3>Equipo</h3>
            <p className="muted">Gestiona quién accede a esta empresa y con qué rol.</p>
            <button type="button" className="btn" onClick={onOpenMembers}>
              Ver miembros
            </button>
          </article>
        ) : null}
      </div>
    </section>
  );
}

// ------------------------------------------------------------------ miembros
export function MembersView() {
  const { run, tenant, config, me } = useSession();
  const [members, setMembers] = useState<Member[] | null>(null);
  const [assignable, setAssignable] = useState<string[]>([]);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState<{ tone: "ok" | "error"; text: string } | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [list, ws] = await Promise.all([run((s) => api.members(s)), run((s) => api.workspace(s))]);
      setMembers(list);
      setAssignable(ws.assignable_roles);
    } catch (e) {
      setError(e);
    }
  }, [run]);

  useEffect(() => {
    setMembers(null);
    void load();
  }, [load, tenant?.id]);

  async function act(task: () => Promise<unknown>, success: string, targetDisabled = false) {
    setNotice(null);
    try {
      await task();
      setNotice({ tone: "ok", text: success });
      await load();
    } catch (e) {
      const text = targetDisabled && e instanceof ApiError && e.code === "user_disabled" ? "El usuario está deshabilitado." : describeError(e);
      setNotice({ tone: "error", text });
    }
  }

  if (error) return <ErrorState error={error} />;
  if (!members) return <Loading label="Cargando miembros…" />;
  return (
    <section aria-labelledby="mem-title">
      <header className="page-head">
        <div>
          <h2 id="mem-title">Miembros</h2>
          <p className="muted">{members.length} {members.length === 1 ? "persona" : "personas"} con acceso a {tenant?.name}.</p>
        </div>
      </header>
      {notice ? (
        <p className={`notice notice-${notice.tone}`} role={notice.tone === "error" ? "alert" : "status"}>
          {notice.text}
        </p>
      ) : null}
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th scope="col">Correo</th>
              <th scope="col">Rol</th>
              <th scope="col">Estado</th>
              <th scope="col">
                <span className="sr-only">Acciones</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {members.map((m) => {
              const editable = assignable.includes(m.role) && m.user_id !== me?.user_id; // la propia membresía no se modifica
              return (
                <tr key={m.user_id}>
                  <td>{m.email}</td>
                  <td>
                    {editable ? (
                      <select
                        aria-label={`Rol de ${m.email}`}
                        value={m.role}
                        onChange={(e) => void act(() => run((s) => api.changeRole(s, m.user_id, e.target.value)), "Rol actualizado.")}
                      >
                        {assignable.map((r) => (
                          <option key={r} value={r}>
                            {ROLE_LABEL[r] ?? r}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <RoleBadge role={m.role} />
                    )}
                  </td>
                  <td>{m.status === "active" ? "Activo" : "Deshabilitado"}</td>
                  <td className="actions">
                    {editable ? (
                      <button
                        type="button"
                        className="btn btn-danger"
                        onClick={() => {
                          if (window.confirm(`¿Revocar el acceso de ${m.email}?`)) {
                            void act(() => run((s) => api.revoke(s, m.user_id)), "Acceso revocado.");
                          }
                        }}
                      >
                        Revocar
                      </button>
                    ) : null}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <AddMember
        roles={assignable}
        defaultIssuer={config?.issuer ?? ""}
        onAdd={(body) => act(() => run((s) => api.addMember(s, body)), "Miembro incorporado.", true)}
      />
    </section>
  );
}

function AddMember({
  roles,
  defaultIssuer,
  onAdd,
}: {
  roles: string[];
  defaultIssuer: string;
  onAdd: (body: { issuer: string; subject: string; role: string }) => Promise<void>;
}) {
  const [issuer, setIssuer] = useState(defaultIssuer);
  const [subject, setSubject] = useState("");
  const [role, setRole] = useState(roles.includes("viewer") ? "viewer" : (roles[0] ?? ""));
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    await onAdd({ issuer: issuer.trim(), subject: subject.trim(), role });
    setBusy(false);
    setSubject("");
  }

  return (
    <form className="panel form" onSubmit={(e) => void submit(e)}>
      <h3>Incorporar un miembro</h3>
      <p className="muted">
        Solo se pueden incorporar personas ya dadas de alta en la plataforma, identificadas por su emisor y su
        identificador de usuario. Las invitaciones por correo llegarán más adelante.
      </p>
      <label>
        Emisor de identidad
        <input value={issuer} onChange={(e) => setIssuer(e.target.value)} required inputMode="url" autoComplete="off" />
      </label>
      <label>
        Identificador de usuario (sub)
        <input value={subject} onChange={(e) => setSubject(e.target.value)} required maxLength={255} autoComplete="off" />
      </label>
      <label>
        Rol
        <select value={role} onChange={(e) => setRole(e.target.value)}>
          {roles.map((r) => (
            <option key={r} value={r}>
              {ROLE_LABEL[r] ?? r}
            </option>
          ))}
        </select>
      </label>
      <button type="submit" className="btn btn-primary" disabled={busy || !roles.length}>
        {busy ? "Incorporando…" : "Incorporar"}
      </button>
    </form>
  );
}

// ------------------------------------------------------------------ errores
export function ErrorState({ error }: { error: unknown }) {
  const { logout } = useSession();
  if (error instanceof ApiError && error.code === "insufficient_role") {
    return <StateMessage title="Sin permisos" tone="warning">No tienes permisos para ver esta sección con tu rol actual.</StateMessage>;
  }
  if (error instanceof ApiError && (error.code === "tenant_forbidden" || error.code === "tenant_inactive")) {
    return <StateMessage title="Empresa no disponible" tone="warning">{describeError(error)}</StateMessage>;
  }
  if (error instanceof ApiError && error.code === "token_expired") return null; // la sesión mostrará su propia pantalla
  return (
    <StateMessage
      title="No se pudo completar la operación"
      tone="danger"
      action={
        <button type="button" className="btn" onClick={logout}>
          Cerrar sesión
        </button>
      }
    >
      {describeError(error)}
    </StateMessage>
  );
}
