import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  // npm may hoist UI packages above this workspace while keeping the web
  // runtime's React local to it (for example when React Native pins another
  // patch release). Force every browser dependency onto the web runtime's
  // single React instance so hooks share the renderer's dispatcher.
  resolve: {
    dedupe: ["react", "react-dom"]
  },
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
