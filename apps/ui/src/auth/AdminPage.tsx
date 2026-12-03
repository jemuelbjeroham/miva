/**
 * Config (admins only): user management. Add a user (local account, with a role and a first password), edit one
 * (name, email, role, a new password, enable / disable) or delete one. The backend enforces the same rules (only
 * admins; nobody removes their own admin role or account; the last admin stays). Logs carry usernames, roles and
 * the action only, never a password.
 */
import { useCallback, useEffect, useState, type FormEvent } from "react";
import type { UserProfile, UserRole } from "../contracts";
import { hhmm } from "../lib/format";
import { errorMessage } from "../lib/log";
import { useAdapters, useLog } from "../state/adapters";
import { useSession } from "../state/auth";

const ROLES: { value: UserRole; label: string; hint: string }[] = [
  { value: "operator", label: "Operator", hint: "the operator console" },
  { value: "sre", label: "SRE", hint: "the SRE console, and the operator console read-only" },
  { value: "admin", label: "Admin", hint: "everything, including user management" },
];

interface Draft {
  username: string;
  display_name: string;
  email: string;
  role: UserRole;
  password: string;
  disabled: boolean;
}

const EMPTY: Draft = { username: "", display_name: "", email: "", role: "operator", password: "", disabled: false };

function UserForm({ initial, editing, onSave, onCancel }: {
  initial: Draft;
  editing: UserProfile | null;
  onSave: (d: Draft) => Promise<void>;
  onCancel: () => void;
}) {
  const [d, setD] = useState<Draft>(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => setD((x) => ({ ...x, [k]: v }));
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!editing && !/^[a-z0-9][a-z0-9._-]{1,62}$/.test(d.username)) return setError("Usernames: lower case letters, digits, . _ - (2 to 63).");
    if (!d.display_name.trim()) return setError("Give the person's name.");
    if ((!editing || d.password) && d.password.length < 8) return setError("Passwords need at least 8 characters.");
    setBusy(true);
    setError(null);
    try {
      await onSave(d);
    } catch (err) {
      setError((err as Error).message || "That did not save.");
    } finally {
      setBusy(false);
    }
  };
  const id = editing ? `user-${editing.id}` : "user-new";
  return (
    <form className="user-form" onSubmit={(e) => void submit(e)} aria-label={editing ? `Edit ${editing.username}` : "Add a user"}>
      <div className="user-grid">
        <label htmlFor={`${id}-username`}>
          Username
          <input id={`${id}-username`} value={d.username} disabled={!!editing} maxLength={63} autoComplete="off"
                 onChange={(e) => set("username", e.target.value.toLowerCase())} />
        </label>
        <label htmlFor={`${id}-name`}>
          Name
          <input id={`${id}-name`} value={d.display_name} maxLength={120} onChange={(e) => set("display_name", e.target.value)} />
        </label>
        <label htmlFor={`${id}-email`}>
          Email <span className="faint">(optional)</span>
          <input id={`${id}-email`} type="email" value={d.email} maxLength={254} onChange={(e) => set("email", e.target.value)} />
        </label>
        <label htmlFor={`${id}-role`}>
          Role
          <select id={`${id}-role`} value={d.role} onChange={(e) => set("role", e.target.value as UserRole)}>
            {ROLES.map((r) => (
              <option key={r.value} value={r.value}>
                {r.label}: {r.hint}
              </option>
            ))}
          </select>
        </label>
        {(!editing || editing.provider === "local") && (
          <label htmlFor={`${id}-password`}>
            {editing ? "New password" : "Password"} {editing && <span className="faint">(leave empty to keep it)</span>}
            <input id={`${id}-password`} type="password" value={d.password} autoComplete="new-password" maxLength={256}
                   onChange={(e) => set("password", e.target.value)} />
          </label>
        )}
        {editing && (
          <label className="user-check" htmlFor={`${id}-disabled`}>
            <input id={`${id}-disabled`} type="checkbox" checked={d.disabled} onChange={(e) => set("disabled", e.target.checked)} />
            Disabled (can't sign in)
          </label>
        )}
      </div>
      <div className="actions">
        <button className="btn btn-primary" type="submit" disabled={busy}>
          {busy ? "Saving…" : editing ? "Save changes" : "Add user"}
        </button>
        <button className="btn" type="button" onClick={onCancel} disabled={busy}>
          Cancel
        </button>
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </form>
  );
}

export function UserManagement() {
  const { auth } = useAdapters();
  const log = useLog();
  const me = useSession();
  const [users, setUsers] = useState<UserProfile[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [mode, setMode] = useState<{ kind: "none" } | { kind: "add" } | { kind: "edit"; user: UserProfile }>({ kind: "none" });
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setUsers(await auth.users());
      setError(null);
    } catch (e) {
      setError(`Could not load users: ${errorMessage(e)}`);
    }
  }, [auth]);

  useEffect(() => {
    void load();
  }, [load]);

  const add = async (d: Draft) => {
    const u = await auth.createUser({ username: d.username, display_name: d.display_name.trim(), role: d.role, password: d.password,
                                      email: d.email.trim() || null });
    log.info("users.created", { username: u.username, role: u.role });
    setMode({ kind: "none" });
    await load();
  };

  const edit = async (user: UserProfile, d: Draft) => {
    const u = await auth.updateUser(user.id, {
      display_name: d.display_name.trim(), role: d.role, email: d.email.trim() || null, disabled: d.disabled,
      ...(d.password ? { password: d.password } : {}),
    });
    log.info("users.updated", { username: u.username, role: u.role, password_changed: !!d.password, disabled: u.disabled });
    setMode({ kind: "none" });
    await load();
  };

  const remove = async (user: UserProfile) => {
    try {
      await auth.deleteUser(user.id);
      log.info("users.deleted", { username: user.username });
      setConfirmDelete(null);
      await load();
    } catch (e) {
      setError(errorMessage(e));
      setConfirmDelete(null);
    }
  };

  return (
    <section className="widget" aria-labelledby="users-title">
      <div className="row-between">
        <h2 id="users-title" className="widget-title">User management</h2>
        {mode.kind === "none" && (
          <button className="btn btn-primary" type="button" onClick={() => setMode({ kind: "add" })}>
            Add user
          </button>
        )}
      </div>
      {mode.kind === "add" && <UserForm initial={EMPTY} editing={null} onSave={add} onCancel={() => setMode({ kind: "none" })} />}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {users === null ? (
        <p className="muted small">Loading users…</p>
      ) : (
        <div className="table-wrap">
          <table className="users-table">
            <thead>
              <tr>
                <th scope="col">User</th>
                <th scope="col">Role</th>
                <th scope="col">Sign-in</th>
                <th scope="col">Last sign-in</th>
                <th scope="col">
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {users.map((u) =>
                mode.kind === "edit" && mode.user.id === u.id ? (
                  <tr key={u.id}>
                    <td colSpan={5}>
                      <UserForm
                        editing={u}
                        initial={{ username: u.username, display_name: u.display_name, email: u.email ?? "", role: u.role, password: "", disabled: u.disabled }}
                        onSave={(d) => edit(u, d)}
                        onCancel={() => setMode({ kind: "none" })}
                      />
                    </td>
                  </tr>
                ) : (
                  <tr key={u.id} className={u.disabled ? "user-disabled" : undefined}>
                    <td>
                      <strong>{u.display_name}</strong> <span className="mono small muted">{u.username}</span>
                      {u.id === me?.user.id && <span className="pill pill-quiet">you</span>}
                      {u.disabled && <span className="pill s2">disabled</span>}
                    </td>
                    <td>{ROLES.find((r) => r.value === u.role)?.label}</td>
                    <td className="small muted">{u.provider === "sso" ? "SSO" : "MIVA account"}</td>
                    <td className="small muted">{u.last_login_at ? hhmm(u.last_login_at) : "never"}</td>
                    <td>
                      <div className="actions">
                        <button className="btn" type="button" onClick={() => setMode({ kind: "edit", user: u })} aria-label={`Edit ${u.username}`}>
                          Edit
                        </button>
                        {confirmDelete === u.id ? (
                          <>
                            <button className="btn btn-danger" type="button" onClick={() => void remove(u)} aria-label={`Confirm delete ${u.username}`}>
                              Delete {u.username}?
                            </button>
                            <button className="btn" type="button" onClick={() => setConfirmDelete(null)}>
                              Keep
                            </button>
                          </>
                        ) : (
                          <button className="btn" type="button" onClick={() => setConfirmDelete(u.id)} disabled={u.id === me?.user.id}
                                  aria-label={`Delete ${u.username}`}>
                            Delete
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                ),
              )}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export function AdminPage() {
  return (
    <div className="app admin-page">
      <header className="admin-head">
        <h1>Config</h1>
        <p className="muted">Who can use MIVA, and what they can open.</p>
      </header>
      <UserManagement />
    </div>
  );
}
