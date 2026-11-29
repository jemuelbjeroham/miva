import { Component, useEffect, useState, type ErrorInfo, type ReactNode } from "react";
import { errorMessage, type Logger } from "./lib/log";
import { OperatorPage } from "./operator/OperatorPage";
import { SourcePage } from "./operator/SourcePage";
import { LogScope, useLog } from "./state/adapters";
import { SrePage } from "./sre/SrePage";

/**
 * Two consoles in one app; hash routing keeps static hosting trivial.
 *   #/sre (default) · #/operator · #/operator/source/<source id>
 */
export type Route = { page: "sre" } | { page: "operator" } | { page: "source"; sourceId: string };

export function parseRoute(hash: string): Route {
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

export function App() {
  const [route, setRoute] = useState(() => parseRoute(window.location.hash));
  useEffect(() => {
    const on = () => setRoute(parseRoute(window.location.hash));
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  const consoleName = route.page === "sre" ? "sre" : "operator";
  const page =
    route.page === "source" ? <SourcePage key={route.sourceId} sourceId={route.sourceId} /> : route.page === "operator" ? <OperatorPage /> : <SrePage />;
  return (
    <LogScope fields={{ console: consoleName }}>
      <PageView key={route.page === "source" ? `source:${route.sourceId}` : route.page} route={route}>
        {page}
      </PageView>
    </LogScope>
  );
}
