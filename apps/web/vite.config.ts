import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes("node_modules")) return undefined;
          if (id.includes("/react/") || id.includes("/react-dom/") || id.includes("/scheduler/")) {
            return "react";
          }
          if (
            id.includes("/@rc-component/")
            || id.includes("/@ant-design/")
            || /\/node_modules\/rc-[^/]+\//u.test(id)
          ) {
            return "antd-controls";
          }
          if (id.includes("/antd/")) return "antd";
          if (id.includes("/lucide-react/")) return "icons";
          return "vendor";
        }
      }
    }
  },
  server: {
    proxy: {
      "/api": {
        target: "http://127.0.0.1:4100",
        changeOrigin: false
      }
    }
  }
});
