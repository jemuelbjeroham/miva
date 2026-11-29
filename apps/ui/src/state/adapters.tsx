import { createContext, useContext, useMemo, type ReactNode } from "react";
import type { Adapters } from "../adapters/ports";
import type { LogFields, Logger } from "../lib/log";

const Ctx = createContext<Adapters | null>(null);
const LogCtx = createContext<Logger | null>(null);

export function AdaptersProvider({ adapters, children }: { adapters: Adapters; children: ReactNode }) {
  return <Ctx.Provider value={adapters}>{children}</Ctx.Provider>;
}

export function useAdapters(): Adapters {
  const a = useContext(Ctx);
  if (!a) throw new Error("useAdapters outside <AdaptersProvider>");
  return a;
}

/** Everything logged inside carries `fields` (e.g. which console). Nests. */
export function LogScope({ fields, children }: { fields: LogFields; children: ReactNode }) {
  const parent = useLog();
  const key = JSON.stringify(fields);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const log = useMemo(() => parent.child(fields), [parent, key]);
  return <LogCtx.Provider value={log}>{children}</LogCtx.Provider>;
}

/** The nearest scoped logger, else the root one from the adapters. */
export function useLog(): Logger {
  const scoped = useContext(LogCtx);
  const a = useContext(Ctx);
  if (scoped) return scoped;
  if (!a) throw new Error("useLog outside <AdaptersProvider>");
  return a.log;
}
