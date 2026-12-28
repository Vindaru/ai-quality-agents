import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The SPA is built to app/web/dist and served by the API on the same origin,
// so the session cookie, the OIDC redirects and the API share one host.
export default defineConfig({
  root: "app/web",
  plugins: [react()],
  build: { outDir: "dist", emptyOutDir: true },
  server: { proxy: { "/api": "http://localhost:3000", "/auth": "http://localhost:3000", "/idp": "http://localhost:3000" } },
});
