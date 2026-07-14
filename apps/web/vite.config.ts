import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5174,
    host: "0.0.0.0",
    allowedHosts: [
      "climbing-guide-ingest.tailfc55f6.ts.net"
    ]
  },
  preview: {
    port: 5174,
    host: "0.0.0.0",
    allowedHosts: [
      "climbing-guide-ingest.tailfc55f6.ts.net"
    ]
  }
});
