import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router";
import "./styles/fonts.css";
import "./styles/tokens.css";
import "./styles/app.css";
import "./styles/premiumWorkspace.css";
import "./styles/premiumApp.css";
import "./styles/feedback.css";
import "./styles/set.css";
import { initTheme } from "./lib/theme.js";
import { installModalFocus } from "./lib/modalFocus.js";
import { installTabKeys } from "./lib/tabKeys.js";
import { installFocusRescue } from "./lib/focusRescue.js";
import { installSingleKeyGuard } from "./lib/singleKeys.js";
import { initDrawStyle } from "./lib/drawStyles.js";
import { initDraftOutline } from "./lib/draftOutline.js";
import { AuthProvider, useAuth } from "./auth.jsx";
import { ProductProvider } from "./product.jsx";
import Shell from "./components/Shell.jsx";
import Dashboard from "./pages/Dashboard.jsx";
import { loadHostedWorkspaceFlag } from "./lib/hostedWorkspace.js";
import { api } from "./api.js";
import NotFound from "./pages/NotFound.jsx";
import ErrorBoundary from "./components/ErrorBoundary.jsx";
import { I18nextProvider } from "react-i18next";
import i18n from "./i18n/index.js";
import Toaster from "./components/Toaster.jsx";
import DialogHost from "./components/DialogHost.jsx";
import { tx } from "./i18n/index.js";

// Route-level code splitting: initial boot loads only Shell + Dashboard, deferring heavy
// pages (TakeoffCanvas, pdfjs-dist, jsts, three, react-data-grid, etc.) until navigated to.
const OwnerDashboard = React.lazy(() => import("./pages/OwnerDashboard.jsx"));
const ManagerDashboard = React.lazy(() => import("./pages/ManagerDashboard.jsx"));
const NewProject = React.lazy(() => import("./pages/NewProject.jsx"));
const ProjectDetail = React.lazy(() => import("./pages/ProjectDetail.jsx"));
const TakeoffCanvas = React.lazy(() => import("./pages/TakeoffCanvas.jsx"));
const UserGuide = React.lazy(() => import("./pages/UserGuide.jsx"));
const About = React.lazy(() => import("./pages/About.jsx"));
const Login = React.lazy(() => import("./pages/Login.jsx"));
const Settings = React.lazy(() => import("./pages/Settings.jsx"));
const SetupFlow = React.lazy(() => import("./pages/Setup/SetupFlow.jsx"));   // /setup/:sheet — company setup sheets (redesign v2 §2)
const Library = React.lazy(() => import("./pages/Library.jsx"));
const AgentApproval = React.lazy(() => import("./pages/AgentApproval.jsx"));
const Inbox = React.lazy(() => import("./pages/Inbox.jsx"));
const Bids = React.lazy(() => import("./pages/Bids.jsx"));
const SetGallery = React.lazy(() => import("./pages/SetGallery.jsx"));   // /dev/set — the set foundation gallery

initTheme();   // index.html set data-theme pre-paint; this keeps it live
{
  const config = api.authConfig();
  config.catch(() => {});
  loadHostedWorkspaceFlag(() => config);   // Teams (seats, roles, sharing) only in a hosted workspace (lib/hostedWorkspace.js)
}
initDrawStyle();      // drawing-style preference — cross-tab sync via `storage`
initDraftOutline();   // outline-while-drawing preference — same idiom
installTabKeys();   // every [role=tablist]: one Tab stop, arrow keys between tabs
installSingleKeyGuard();   // WCAG 2.1.4: the canvas's bare-letter shortcuts can be switched off
installFocusRescue();   // focus lost to <body> because its element was removed: back to the page heading
installModalFocus();   // every aria-modal dialog: focus in on open, Tab kept inside, focus back to the opener on close

// A deploy replaces the hashed chunks this tab was built against, so its next lazy import 404s
// (vite:preloadError). Reload once to pick up the new build; the stamp stops a reload loop when the
// chunk is genuinely broken, and the error then reaches the page's error boundary.
window.addEventListener("vite:preloadError", (event) => {
  let last = 0;
  try { last = Number(sessionStorage.getItem("otp_preload_reload")) || 0; } catch { /* storage blocked */ }
  if (Date.now() - last < 60_000) return;
  try { sessionStorage.setItem("otp_preload_reload", String(Date.now())); } catch { /* storage blocked */ }
  event.preventDefault();
  window.location.reload();
});

// /projects → / (the Projects dashboard), keeping ?filters and #hash.
function ProjectsAlias() {
  const loc = useLocation();
  return <Navigate to={{ pathname: "/", search: loc.search, hash: loc.hash }} replace />;
}

function PageFallback({ fullHeight = false }) {
  return (
    <div
      aria-busy="true"
      style={{
        height: fullHeight ? "100vh" : "100%",
        minHeight: 240,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        background: "var(--paper-bright)",
      }}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: 10, width: 260 }}>
        <div className="skeleton" style={{ height: 14, width: "60%" }} />
        <div className="skeleton" style={{ height: 10, width: "92%" }} />
        <div className="skeleton" style={{ height: 10, width: "78%" }} />
      </div>
    </div>
  );
}

function Gate() {
  const { loading, mustLogin, isManager, isOwner } = useAuth();
  if (loading) {
    return <PageFallback fullHeight />;
  }
  // The local app answers /api/me with its signed-in user; only a password-gated server shows the sign-in page.
  if (mustLogin) return <React.Suspense fallback={<PageFallback fullHeight />}><Login /></React.Suspense>;
  return (
    <ErrorBoundary name="app" label={tx("Something went wrong")} reload>
      <React.Suspense fallback={<PageFallback />}>
        <Routes>
          <Route path="/dev/set" element={<SetGallery />} />
          <Route element={<Shell />}>
            <Route path="/" element={<Dashboard />} />
            {/* Every bid in progress and every invitation not started yet, by due date (pages/Bids.jsx). */}
            <Route path="/bids" element={<Bids />} />
            <Route path="/owner" element={(isOwner || isManager) ? <OwnerDashboard /> : <Navigate to="/" replace />} />
            <Route path="/dashboard" element={isManager ? <ManagerDashboard /> : <Navigate to="/" replace />} />
            {/* The dashboard at / is titled Projects: an old link or a typed /projects lands there, filters kept. */}
            <Route path="/projects" element={<ProjectsAlias />} />
            <Route path="/projects/new" element={<NewProject />} />
            <Route path="/projects/:id" element={<ProjectDetail />} />
            <Route path="/projects/:id/canvas" element={<TakeoffCanvas />} />
            <Route path="/guide" element={<UserGuide />} />
            <Route path="/about" element={<About />} />
            <Route path="/library" element={<Library />} />
            <Route path="/marketplace" element={<Navigate to="/settings#account-ai" replace />} />
            <Route path="/inbox" element={<Inbox />} />
            {/* the review link an MCP-connected agent hands the person for an exact-action approval (pages/AgentApproval.jsx) */}
            <Route path="/approvals/:projectId/:approvalId" element={<AgentApproval />} />
            {/* Contacts moved into Settings (2026-10-21): old links land there. */}
            <Route path="/contacts" element={<Navigate to="/settings#contacts" replace />} />
            <Route path="/settings" element={<Settings />} />
            <Route path="/setup/:sheet?" element={<SetupFlow />} />
            <Route path="*" element={<NotFound />} />
          </Route>
        </Routes>
      </React.Suspense>
    </ErrorBoundary>
  );
}

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <I18nextProvider i18n={i18n}>
    <BrowserRouter>
      <ProductProvider>
        <AuthProvider>
          <Gate />
          <Toaster />
          <DialogHost />
        </AuthProvider>
      </ProductProvider>
    </BrowserRouter>
    </I18nextProvider>
  </React.StrictMode>
);
