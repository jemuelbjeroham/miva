/**
 * The signed-in user, for the whole app. Asks the backend who is signed in (GET /auth/me) at start; the session
 * itself is an httpOnly cookie the console never sees. A 401 from any call (session expired, user removed) brings
 * the sign-in page back. Logs carry the username and role only, never a password.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import type { ConsoleAccess, ConsoleName, SessionInfo } from "../contracts";
import { errorMessage } from "../lib/log";
import { SIGNED_OUT_EVENT, setTicketProvider } from "../lib/session";
import { useAdapters, useLog } from "./adapters";

export type AuthState = { status: "loading" } | { status: "signed_out" } | { status: "signed_in"; session: SessionInfo };

interface AuthCtx {
  state: AuthState;
  login(username: string, password: string): Promise<void>;
  logout(): Promise<void>;
  refresh(): Promise<void>;
  access(console: ConsoleName): ConsoleAccess;
}

const Ctx = createContext<AuthCtx | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const { auth } = useAdapters();
  const log = useLog();
  const [state, setState] = useState<AuthState>({ status: "loading" });

  const refresh = useCallback(async () => {
    try {
      const s = await auth.me();
      setState(s ? { status: "signed_in", session: s } : { status: "signed_out" });
    } catch (e) {
      log.warn("auth.me_failed", { error: errorMessage(e) });
      setState({ status: "signed_out" });
    }
  }, [auth, log]);

  useEffect(() => {
    setTicketProvider((c) => auth.wsTicket(c));
    void refresh();
    const gone = () => void refresh();
    window.addEventListener(SIGNED_OUT_EVENT, gone);
    return () => window.removeEventListener(SIGNED_OUT_EVENT, gone);
  }, [auth, refresh]);

  const value = useMemo<AuthCtx>(
    () => ({
      state,
      refresh,
      async login(username, password) {
        const s = await auth.login(username, password);
        log.info("auth.signed_in", { user: s.user.username, role: s.user.role });
        setState({ status: "signed_in", session: s });
      },
      async logout() {
        const who = state.status === "signed_in" ? state.session.user.username : null;
        try {
          await auth.logout();
        } finally {
          log.info("auth.signed_out", { user: who });
          setState({ status: "signed_out" });
        }
      },
      access(console) {
        return state.status === "signed_in" ? state.session.consoles[console] : "none";
      },
    }),
    [auth, log, refresh, state],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useAuth(): AuthCtx {
  const c = useContext(Ctx);
  if (!c) throw new Error("useAuth outside AuthProvider");
  return c;
}

/** The signed-in session (components rendered behind the sign-in guard only). */
export function useSession(): SessionInfo | null {
  const { state } = useAuth();
  return state.status === "signed_in" ? state.session : null;
}
