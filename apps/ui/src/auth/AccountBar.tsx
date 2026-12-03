/**
 * Who is signed in, the consoles they may open, and sign-out. Also the change-password prompt (always offered from
 * the menu; shown open while the account still has the bootstrap password).
 */
import { useState, type FormEvent } from "react";
import { errorMessage } from "../lib/log";
import { useAdapters, useLog } from "../state/adapters";
import { useAuth, useSession } from "../state/auth";

const ROLE_LABEL = { admin: "Admin", sre: "SRE", operator: "Operator" } as const;

export function PasswordForm({ onDone }: { onDone: () => void }) {
  const { auth } = useAdapters();
  const { refresh } = useAuth();
  const log = useLog();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [again, setAgain] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (next.length < 8) return setError("Use at least 8 characters.");
    if (next !== again) return setError("The new passwords don't match.");
    setBusy(true);
    setError(null);
    try {
      await auth.changePassword(current, next);
      log.info("auth.password_changed", {});
      await refresh();
      onDone();
    } catch (err) {
      log.warn("auth.password_failed", { error: errorMessage(err) });
      setError((err as Error).message || "The password was not changed.");
    } finally {
      setBusy(false);
    }
  };
  return (
    <form className="pw-form" onSubmit={(e) => void submit(e)} aria-label="Change password">
      <label htmlFor="pw-current">Current password</label>
      <input id="pw-current" type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} />
      <label htmlFor="pw-new">New password</label>
      <input id="pw-new" type="password" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} />
      <label htmlFor="pw-again">New password again</label>
      <input id="pw-again" type="password" autoComplete="new-password" value={again} onChange={(e) => setAgain(e.target.value)} />
      <div className="actions">
        <button className="btn btn-primary" type="submit" disabled={busy || !current || !next}>
          {busy ? "Saving…" : "Change password"}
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

export function AccountBar({ page }: { page: string }) {
  const s = useSession();
  const { logout, access } = useAuth();
  const [pw, setPw] = useState(false);
  if (!s) return null;
  const links = [
    { href: "#/sre", label: "SRE console", show: access("sre") !== "none", on: page === "sre" },
    { href: "#/operator", label: access("operator") === "read" ? "Operator console (view)" : "Operator console",
      show: access("operator") !== "none", on: page === "operator" || page === "source" },
    { href: "#/admin", label: "Config", show: access("admin") !== "none", on: page === "admin" },
  ].filter((l) => l.show);
  return (
    <>
      <nav className="account-bar" aria-label="Account">
        <div className="actions">
          {links.map((l) => (
            <a key={l.href} href={l.href} className={l.on ? "acct-link on" : "acct-link"} aria-current={l.on ? "page" : undefined}>
              {l.label}
            </a>
          ))}
        </div>
        <div className="actions">
          <span className="small" aria-label="Signed in as">
            {s.user.display_name} <span className="pill pill-quiet">{ROLE_LABEL[s.user.role]}</span>
          </span>
          {s.user.provider === "local" && (
            <button className="btn" type="button" onClick={() => setPw((v) => !v)}>
              Password
            </button>
          )}
          <button className="btn" type="button" onClick={() => void logout()}>
            Sign out
          </button>
        </div>
      </nav>
      {(pw || s.default_password) && (
        <section className="widget pw-banner" aria-label="Password">
          {s.default_password && (
            <p className="tone-warn" role="note">
              This account still has the default password. Change it before going live.
            </p>
          )}
          <PasswordForm onDone={() => setPw(false)} />
        </section>
      )}
    </>
  );
}
