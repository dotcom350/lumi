import "@fontsource-variable/inter";
import "./styles/index.css";

import { lazy, StrictMode, Suspense } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Route, Routes } from "react-router-dom";

import { DisplayApp } from "./display/DisplayApp";
import { startClockSync } from "./lib/time";

// Clocks follow the server's time, not this device's (which may be set wrong by hand).
startClockSync();

// The admin dashboard is a separate chunk so the display stays lean on low-power hardware.
const AdminApp = lazy(() => import("./admin/AdminApp").then((m) => ({ default: m.AdminApp })));

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter>
      <Routes>
        <Route
          path="/admin/*"
          element={
            <Suspense fallback={<div className="h-dvh bg-background" />}>
              <AdminApp />
            </Suspense>
          }
        />
        <Route path="*" element={<DisplayApp />} />
      </Routes>
    </BrowserRouter>
  </StrictMode>,
);
