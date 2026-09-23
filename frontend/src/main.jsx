import React from "react";
import { createRoot } from "react-dom/client";
import App from "./App.jsx";
import "./styles.css";

createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);

// Registering a service worker is what makes the dashboard installable to a
// phone's home screen. Only served over HTTPS or localhost, so this is a no-op
// on a plain LAN IP.
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker
      .register("/sw.js")
      .catch((e) => console.warn("Service worker registration failed:", e));
  });
}
