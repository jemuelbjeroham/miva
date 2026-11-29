import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createAdapters } from "./adapters";
import { App } from "./App";
import { readConfig } from "./config";
import { errorMessage } from "./lib/log";
import { AdaptersProvider } from "./state/adapters";
import "./styles/app.css";
import "./styles/operator.css";

const cfg = readConfig();
const adapters = createAdapters(cfg);
const log = adapters.log;
log.info("ui.start", { mode: adapters.mode, level: cfg.logLevel, path: window.location.hash || "#/sre" });

// Anything that escapes React (event handlers, timers, promises): logged, never shown raw to the operator.
window.addEventListener("error", (e) => log.error("ui.error", { error: e.message, file: e.filename?.split("/").pop() ?? null, line: e.lineno ?? null }));
window.addEventListener("unhandledrejection", (e) => log.error("ui.unhandled_rejection", { error: errorMessage(e.reason) }));

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <AdaptersProvider adapters={adapters}>
      <App />
    </AdaptersProvider>
  </StrictMode>,
);
