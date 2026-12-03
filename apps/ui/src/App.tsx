import { Component, useEffect, useState, type ErrorInfo, type ReactNode } from "react";
import { errorMessage, type Logger } from "./lib/log";
import { OperatorPage } from "./operator/OperatorPage";
import { SourcePage } from "./operator/SourcePage";
import { LogScope, useLog } from "./state/adapters";
import { SrePage } from "./sre/SrePage";
import { AccountBar } from "./auth/AccountBar";
import { AdminPage } from "./auth/AdminPage";
import { SignInPage } from "./auth/SignInPage";
import type { ConsoleAccess, ConsoleName } from "./contracts";
import { AuthProvider, useAuth } from "./state/auth";

/**
 * Two consoles and the admin's config in one app, behind sign-in; hash routing keeps static hosting trivial.
 *   #/signin · #/sre (default) · #/operator · #/operator/source/<source id> · #/admin
 * What a person may open comes from their session (their role): admin everything; sre the SRE console and the
 * operator console read-only; operator the operator console. The backend enforces the same on every call.
 */
export type Route =
  | { page: "sre" }
  | { page: "operator" }
  | { page: "source"; sourceId: string }
  | { page: "admin" }
  | { page: "signin" };

export function parseRoute(hash: string): Route {
  if (hash.startsWith("#/signin")) return { page: "signin" };
  if (hash.startsWith("#/admin")) return { page: "admin" };
  const m = hash.match(/^#\/operator\/source\/([^/?#]+)/);
  if (m) {
    try {
      return { page: "source", sourceId: decodeURIComponent(m[1]) };
    } catch {
      return { page: "operator" };
    }
  }
  return hash.startsWith("#/operator") ? { page: "operator" } : { page: "sre" };
}

/** Logs `ui.crash` and shows a reload prompt instead of a blank console. */
class CrashGuard extends Component<{ log: Logger; children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  componentDidCatch(error: unknown, info: ErrorInfo) {
    const where = info.componentStack?.trim().split("\n")[0]?.trim() ?? null;
    this.props.log.error("ui.crash", { error: errorMessage(error), component: where });
    this.props.log.flush();
  }
  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <div className="app" role="alert" style={{ padding: 32 }}>
        <h1>Something broke in this console</h1>
        <p className="lede">It has been logged. Reload to carry on; MIVA keeps working in the background.</p>
        <button className="btn btn-primary" type="button" onClick={() => window.location.reload()}>
          Reload
        </button>
      </div>
    );
  }
}

function PageView({ route, children }: { route: Route; children: ReactNode }) {
  const log = useLog();
  const sourceId = route.page === "source" ? route.sourceId : undefined;
  useEffect(() => {
    log.info("page.view", { page: route.page, source_id: sourceId });
  }, [log, route.page, sourceId]);
  return <CrashGuard log={log}>{children}</CrashGuard>;
}

/** Where a role lands when the page it asked for is not theirs (or it asked for none). */
export function allowedRoute(route: Route, access: (c: ConsoleName) => ConsoleAccess): Route {
  const sre = access("sre") !== "none";
  const op = access("operator") !== "none";
  const home: Route = sre ? { page: "sre" } : op ? { page: "operator" } : { page: "signin" };
  if (route.page === "signin") return home;
  if (route.page === "admin") return access("admin") === "full" ? route : home;
  if (route.page === "sre") return sre ? route : home;
  return op ? route : home;
}

function Consoles() {
  const { state, access } = useAuth();
  const [route, setRoute] = useState(() => parseRoute(window.location.hash));
  useEffect(() => {
    const on = () => setRoute(parseRoute(window.location.hash));
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  if (state.status === "loading") {
    return (
      <div className="signin-wrap" role="status">
        <p className="muted">Checking your sign-in…</p>
      </div>
    );
  }
  if (state.status === "signed_out") {
    return (
      <LogScope fields={{ console: "signin" }}>
        <SignInPage />
      </LogScope>
    );
  }
  const shown = allowedRoute(route, access);
  const readOnly = access("operator") === "read";
  const consoleName = shown.page === "sre" ? "sre" : shown.page === "admin" ? "admin" : "operator";
  const page =
    shown.page === "source" ? (
      <SourcePage key={shown.sourceId} sourceId={shown.sourceId} readOnly={readOnly} />
    ) : shown.page === "operator" ? (
      <OperatorPage readOnly={readOnly} />
    ) : shown.page === "admin" ? (
      <AdminPage />
    ) : (
      <SrePage />
    );
  return (
    <LogScope fields={{ console: consoleName, user: state.session.user.username }}>
      <AccountBar page={shown.page} />
      <PageView key={shown.page === "source" ? `source:${shown.sourceId}` : shown.page} route={shown}>
        {page}
      </PageView>
    </LogScope>
  );
}

export function App() {
  return (
    <AuthProvider>
      <Consoles />
    </AuthProvider>
  );
}
