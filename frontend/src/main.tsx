import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./styles.css";
import { applyTheme, initialTheme } from "./theme";

applyTheme(initialTheme()); // antes de pintar, para evitar el parpadeo de tema

const container = document.getElementById("root");
if (!container) {
  throw new Error("No se encontró el elemento #root");
}

createRoot(container).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
