import { initializePreferences } from "./workspace-preferences.js";
import React from "react";
import ReactDOM from "react-dom/client";
import "antd/dist/reset.css";
import "./antd-react19.js";
import { App } from "./App.js";

initializePreferences();

const root = document.getElementById("root");
if (!root) throw new Error("Application root is missing.");

ReactDOM.createRoot(root).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
