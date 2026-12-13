import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// In development the API runs on :8000; proxying keeps the app and the API on one origin,
// which the SameSite=Strict session cookie and the CSP (connect-src 'self') both expect.
const api = process.env.CAPCHECK_API ?? "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  server: { port: 5173, proxy: { "/api": api, "/health": api } },
  build: { sourcemap: false },
});
