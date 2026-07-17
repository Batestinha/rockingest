import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  build: {
    chunkSizeWarningLimit: 900,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes("node_modules")) {
            return undefined;
          }
          if (
            id.includes("/antd/")
            || id.includes("/@ant-design/")
            || id.includes("/rc-")
            || id.includes("/@rc-component/")
            || id.includes("/dayjs/")
          ) {
            return "vendor-antd";
          }
          if (id.includes("/lucide-react/")) {
            return "vendor-icons";
          }
          return "vendor";
        }
      }
    }
  },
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
