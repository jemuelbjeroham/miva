/**
 * The sign-in page: a MIVA account (username + password) or the organisation's SSO. The SSO button hands the browser
 * to the backend, which redirects to the organisation's sign-in and back. Errors never say whether the username or
 * the password was wrong. The password is never logged.
 */
import { useEffect, useState, type FormEvent } from "react";
import type { AuthConfig } from "../contracts";
import { errorMessage } from "../lib/log";
import { useAdapters, useLog } from "../state/adapters";
import { useAuth } from "../state/auth";

const SSO_ERRORS: Record<string, string> = {
  sso_unavailable: "SSO is not set up for this MIVA yet. Sign in with your MIVA account.",
  sso_refused: "Your organisation's sign-in did not let you into MIVA. Ask your administrator for access.",
};

export function SignInPage() {
  const { auth } = useAdapters();
  const { login } = useAuth();
  const log = useLog();
  const [cfg, setCfg] = useState<AuthConfig | null>(null);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(() => {
    const code = new URLSearchParams(window.location.hash.split("?")[1] ?? "").get("error");
    return code ? (SSO_ERRORS[code] ?? "Sign-in failed. Try again.") : null;
  });

  useEffect(() => {
    const ctl = new AbortController();
    auth.config(ctl.signal).then(setCfg, (e) => {
      if ((e as Error)?.name !== "AbortError") setError("Could not reach MIVA. Check the backend is running.");
    });
    return () => ctl.abort();
  }, [auth]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!username.trim() || !password) return;
    setBusy(true);
    setError(null);
    try {
      await login(username.trim(), password);
      if (window.location.hash.startsWith("#/signin")) window.location.hash = "#/";
    } catch (err) {
      log.warn("auth.sign_in_failed", { error: errorMessage(err) });
      setError((err as Error).message || "Wrong username or password.");
      setPassword("");
    } finally {
      setBusy(false);
    }
  };

  const sso = () => {
    log.info("auth.sso_start", {});
    window.location.assign(auth.ssoUrl());
  };

  return (
    <div className="signin-wrap">
      <main className="signin-card" aria-labelledby="signin-title">
        <div className="signin-brand">
          <span className="signin-mark" aria-hidden="true">M</span>
          <div>
            <h1 id="signin-title">Sign in to MIVA</h1>
            <p className="muted small">Broadcast operations · control room and SRE consoles</p>
          </div>
        </div>
        {(cfg?.local_enabled ?? true) && (
          <form className="signin-form" onSubmit={(e) => void submit(e)}>
            <label htmlFor="signin-user">Username</label>
            <input id="signin-user" autoComplete="username" autoFocus value={username} maxLength={64}
                   onChange={(e) => setUsername(e.target.value)} />
            <label htmlFor="signin-pass">Password</label>
            <input id="signin-pass" type="password" autoComplete="current-password" value={password} maxLength={256}
                   onChange={(e) => setPassword(e.target.value)} />
            <button className="btn btn-primary signin-submit" type="submit" disabled={busy || !username.trim() || !password}>
              {busy ? "Signing in…" : "Sign in"}
            </button>
          </form>
        )}
        <div className="signin-or" aria-hidden="true"><span>or</span></div>
        <button className="btn signin-sso" type="button" onClick={sso} disabled={cfg !== null && !cfg.sso_enabled}>
          {cfg?.sso_label ?? "Sign in with SSO"}
        </button>
        {cfg !== null && !cfg.sso_enabled && <p className="faint small signin-hint">SSO is not set up for this MIVA yet.</p>}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
      </main>
    </div>
  );
}
