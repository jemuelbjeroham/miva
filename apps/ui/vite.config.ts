import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// Tests run in UTC so time-of-day output (timecodes, fixtures) is the same on every machine.
process.env.TZ = "UTC";

export default defineConfig({
  plugins: [react()],
  server: { port: 5173 },
  test: { environment: "jsdom", globals: true, setupFiles: ["src/test/setup.ts"] },
});
