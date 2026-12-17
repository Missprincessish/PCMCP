import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import "./index.css";
import { LiveProvider } from "./pcmcp/live";

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <LiveProvider>
      <App />
    </LiveProvider>
  </React.StrictMode>,
);
