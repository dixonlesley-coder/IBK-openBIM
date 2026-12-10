# HANDOFF.md — IBK-openBIM: iSystem MEP Specialty + Bidirectional IFC4 + Full 3D Authoring + Local Plan Indexer + Claude/Gemini Multimodal Vision + Google Drive Backup + GitHub Auto-Updater

> **Status: ALL 12 MILESTONES (M1 → M12) COMPLETE & VERIFIED (`v1.4.1`)**
> Updated after every milestone so any engineer or coding agent can verify, extend, or package the integrated platform with zero lost context.

---

## 1. Executive Summary & Repositories

- **Canonical GitHub Repository:** `https://github.com/dixonlesley-coder/IBK-openBIM` (integrated OpenTakeoff AGPL-3.0 base + iSystem MEP Specialty + Bidirectional IFC4 + Full 3D Authoring + 100% Local On-Device Plan & Spec Indexer + 1-Click Google (Gemini) & Claude Browser Sign-In + Claude/Gemini Multimodal Vision Models + Google Drive Workspace Backup + 1-Click Google Antigravity MCP Connector + Signed GitHub Releases Auto-Updater: Python 3.12 FastAPI + React 19 / Vite 8 / Three.js 0.186 + Tauri 2 + Node MCP Server)
- **Local Checkout:** [`/home/antigravity/opentakeoff`](file:///home/antigravity/opentakeoff)
- **Developer Architecture Guide:** [`docs/MEP_SPECIALTY.md`](file:///home/antigravity/opentakeoff/docs/MEP_SPECIALTY.md)
- **Upstream Attribution:** Legally required AGPL-3.0-only & Apache-2.0 copyright notices are preserved exclusively in `LICENSE`, `THIRD-PARTY-NOTICES.md`, `docs/licenses/`, `backend/reading/{LICENSE,NOTICE}`, and `frontend/src/suites/flooring/tile/{LICENSE-APACHE-2.0,NOTICE}` (enforced in CI by `scripts/check_no_kentucky_ai.py`).

---

## 2. Milestone Completion Ledger

| Milestone | Scope Delivered | Status | Verification Gate |
| :--- | :--- | :---: | :--- |
| **M1 — Core & M+P+Fire+HVAC Engine, `.mechx` & Estimate Bridge** | Dart golden oracles (5 buildings + formula tables) · Pure-Python SI `units`, `hydraulics`, `pressure_field`, `geometry`, `standards` (SNI/ventilation/products w/ `// VERIFY` flags), `network` solvers, `.mechx` schema/importer, 32 sizing modules, `project_solver.py`, `mep_api.py`, `mep_estimating_bridge.py` (`isystem_mep_v1` pending `buildup` rows + IDR/USD formatting) | **DONE** | `99/99` Wave 1 core/network/sizing tests + `64/64` `test_mep_oracle_parity.py` (all 5 buildings × 12 oracle sections) + `39/39` `test_mep_api_estimating.py` |
| **M2 — PUIL Electrical Engine, MEP Duty Sync & Calc Reports** | Full PUIL Electrical Engine (`mep_engine/electrical/` + 7 JSON vendor catalogs, 534 parts) · `mep_sync.py` (booster/transfer/fire/jockey/recirc pumps, water heaters, fans, AC units -> electrical ways w/ auto-FRC & vertical legs) · Unified M+E+P+Fire Markdown & ReportLab PDF Calc Reports + Riser & Electrical SLD JSON Layouts (`mep_engine/report/`) | **DONE** | `51/51` `test_mep_electrical_oracle.py` & `test_mep_elec_foundation.py` + `49/49` `test_mep_reports.py` |
| **M3 — React 2D MEP Canvas, Inspector, 4 Views & Bahasa Indonesia (`id`)** | `frontend/src/suites/mep/` (`MepCanvasOverlay`, `MepHeatmapOverlay` [View #1], `MepInspector` w/ `ResultCard`s & Push-to-Estimate, `MepWorkspaceStage` `#mep` stage, `MepBuildingTab`, `MepRiserTab` [View #2], `MepElectricalSldTab` [View #3], `MepIssuesTab` [View #4]) + `frontend/src/locales/id.json` (Bahasa Indonesia + 100% `es`/`fr` parity) | **DONE** | `389+/389+` assertions across all `scripts/test_*.mjs` (incl. `test_i18n.mjs` & `test_mep_frontend_2d.mjs`) + clean Vite `npm run build` (`1,368` modules, `0` errors) |
| **M4 — Bidirectional IFC4 (`IfcOpenShell`) & Full 3D Authoring Mode** | `backend/mep_ifc/` (`arch_import.py`, `mep_import.py`, `ifc_export.py` w/ `Pset_iSystem_*`, `mesh_cache.py` per-storey Y-up `.glb` + 1.2m cut PDFs) · `mep_ifc_api.py` · 3D Clash Engine (`mep_engine/geometry/clash.py`) · Three.js Full 3D Authoring (`scene3dMep.js`, `suites/mep/editor3d/{Mep3DAuthoringView.jsx,workPlane3d.js,routing3d.js,sectionBox3d.js}`, `View3D.jsx` toggle) | **DONE** | `6/6` `test_mep_ifc_clash.py` (`IfcOpenShell` round-trip, GLB, 2D cut PDF, beam/pipe clash & `-0.45m` Z-duck clearance) + `108/108` `test_scene3d_mep.mjs` |
| **M5 — Plan-to-MEP AI Bridge, 22 MCP Tools & Windows Packaging** | `backend/mep_plan_bridge.py` (`linear_networks`, `grids`, `riser_diagrams`, `symbol_sweep` -> idempotent pencil MEP) · `backend/mep_mcp_tools.py` (22 read/pencil/BIM/solve tools in `agent_tools.py` & `mcp/app/catalog.snapshot.json`) · Offline Windows `ODAFileConverter` (`dwg_converter.py` + `cad_to_pdf.py`) · `requirements.txt` & `desktop/requirements-desktop.in` | **DONE** | `10/10` `test_mep_mcp_plan_dwg.py` + `259/259` MCP/security/license/CAD/paid-code pytest suites + `110/110` `mcp/test/unit/*.mjs` + `1/1` `os_parity.e2e.test.mjs` + `12/12` desktop release/lock tests |
| **M6 — 2D Advanced Actions, US IPC/NEC Profile, Live WebGL E2E & CI Workflows** | `geometry/run_straighten.py` + `orchestrator/mep_actions.py` (`straighten`, `auto-place-terminals`, `duplicate-floor` + 2D Straighten preview bar & Grid tool `A`) · Pluggable US/International `standards/us_ipc_nec.py` (`sni_puil` + `us_ipc_nec`) · Live Chromium + WebGL 2.0 E2E (`e2e/mep-ifc4-3d-e2e.mjs`) · Updated `.github/workflows/{ci,desktop}.yml` & `docs/MEP_SPECIALTY.md` | **DONE** | `16/16` `test_mep_us_profile.py` & `test_mep_actions_straighten.py` + Live Chromium/WebGL 2.0 `e2e/mep-ifc4-3d-e2e.mjs` (`0 pageerrors`) + `check_doc_links.mjs` + `leak_scan.sh` + `check_paid_code.py` |
| **M7 — 100% Local On-Device Plan & Spec Indexer (Zero Cloud Registration)** | `backend/local_plan_indexer.py` (drawing pages, sheet titles/numbers, scales, schedules/tables, rooms, tags, callouts, legends, WASM door swings, optional local ONNX OCR, search units, `opentakeoff.project_record.v1` synthesis & refresh, local `query-table`/`page-text`/`page-ocr` query answering) · `backend/local_spec_indexer.py` (local CSI MasterFormat `Generation` builder) · Default-on on-device routing across `plan_reading.py`, `plan_indexer_client.py`, and `served_reading.py` | **DONE** | `3/3` full E2E `test_local_plan_indexer.py` (`0` outbound cloud calls) + local indexing/free-reader suites + `check_paid_code: 0 problem(s)` |
| **M8 — Google Sign-In & Google Cloud Vertex AI (Gemini & Claude, Zero API Keys)** | `backend/google_ai_account.py` (loopback PKCE OAuth 2.0 + 1-click local `gcloud` ADC / Gemini CLI detection & sign-in, Cloud Resource Manager project discovery, `SealedStore` encrypted config/session, zero API keys) · `backend/agent_runtime/vertex_provider.py` (zero-dependency `httpx` Anthropic-compatible `.messages.create()` & `.messages.stream()` adapter for Vertex AI Gemini `2.5`/`3` w/ `thoughtSignature` replay + Vertex AI Claude `4.5`/`3.7` `:rawPredict`/`:streamRawPredict`) · Wired across `provider_settings.py`, `provider_api.py`, `claude.py`, `llm.py`, `agent_core/loop.py`, React UI & all 17 locale catalogs | **DONE** | `9/9` `test_google_vertex_ai.py` + full backend verification + `389/389` Node `scripts/test_*.mjs` suites + Live Chromium DOM audit (`0` `pageerror`s) |
| **M9 — GitHub Releases Startup Auto-Update, Signed Tauri Updater & Top-Bar Update Button** | Configured minisign updater keypair (`TAURI_SIGNING_PRIVATE_KEY` in GitHub Secrets + `pubkey` in `tauri.conf.json`) for signed `latest.json` Tauri updates · Cleaned `desktop/src-tauri/src/updates.rs`, enabled 3s startup check + SHA-256-verified `/__otp_desktop/install-downloaded-update` installer handoff in `shell.rs` & `OTP_APP_VERSION` in `launcher.rs` · Created `backend/github_updater.py` (`/api/app/update/{status,check,download}`, startup warm-up, OS/arch asset matcher, SHA-256 + size verified streaming download & `pending.json`) · Added `frontend/src/lib/appUpdater.js`, `AppUpdateButton.jsx` (`data-testid="top-update-btn"` in workspace topbar & canvas toolbar), and `About.jsx` manual update card (`1.2.0`) | **DONE** | `58/58` Rust `cargo test --no-default-features` + `30/30` `test_github_updater.py`/`test_desktop_usage.py`/`test_security_headers.py` + `390/390` Node `scripts/test_*.mjs` suites (`test_app_updater.mjs`, `i18n ok`) + Live Chromium startup check against GitHub Releases |
| **M10 — 1-Click Browser Sign-In for Google (Gemini) & Claude + 1-Click Google Antigravity MCP Connector (`v1.3.0`)** | `backend/cli_auth_bridge.py` (cross-platform `agy`/`claude`/`gcloud` discovery, TTL-cached auth probes, official user-space auto-installers, and non-blocking browser sign-in job runner `/api/account/browser-signin` + `/api/account/cli-auth/{status,code,cancel}`) · `backend/agent_runtime/cli_provider.py` (Anthropic-compatible `.messages.create()`/`.messages.stream()` adapter for `claude` & `agy` w/ `--json-schema` tool_use & multimodal vision temp-file attachment) · Added `x-goog-user-project` header on Vertex AI & project discovery · `backend/antigravity_connector.py` (`/api/mcp/connect/antigravity` merging `~/.gemini/config/mcp_config.json` w/ atomic `.opentakeoff-backup-*` + `agy mcp add`) · Stripped Windows `\\?\` verbatim path prefix in Rust `paths.rs`, `platform_compat.py`, `mcp_api.py`, and `claude_desktop.py` · Updated `AccountAiTab.jsx`, `Assistant.jsx`, `AccountChip.jsx`, `PaidFeatureLocked.jsx`, `browserSignIn.js`, & all 17 locale catalogs | **DONE** | `59/59` Rust `cargo test --no-default-features` + `118/118` backend integration pytest tests + `391/391` Node `scripts/test_*.mjs` suites (`test_browser_signin_ui.mjs`) + Live Chromium DOM & screenshot audit (`0` `\\?\` prefixes, `0` `pageerror`s) |
| **M11 — Complete Legacy Platform Removal + Claude/Gemini Multimodal Vision + Google Drive Backup + `IBK-openBIM` Rebrand (`v1.4.0`)** | Deleted legacy account/portal/marketplace/gateway modules (`ai_account_api.py` & `ai_features.py` replace legacy platform routes; `OTP_GOOGLE_AI` always enabled; `/api/ai/*` endpoints) · Deleted embedded portal pane & Marketplace UI (`Marketplace.jsx`, `portal.rs`, `portal_gtk.rs`, `mcp` legacy connector) · Replaced all 5 vision/CV modules (`views_vlm.py`, `price_list_reader.py`, `door_detect.py`, `plan_models.py`, `floor_model.py`) with `ai_features.vision_json()` using the signed-in Claude/Gemini client + free local vector/OCR fallbacks · Rewrote `cloud_backup.py` & Settings Cloud Backup UI for **Google Drive API v3** (`IBK-openBIM Backups` folder, resumable upload, SHA-256 verification, nightly schedule, Download & Restore) · Direct Gmail/Outlook OAuth (`mailboxes/oauth.py` auto-reusing `google_ai_account.get_oauth_client_config()`) & decoupled Teams (`OTP_TEAMS_RELAY`) · 100% local `plan_indexer_client.py` · Full `IBK-openBIM` Tauri desktop rebrand (`com.ibk.openbim`, preserving `OpenTakeoff` workspace path continuity & updater pubkey) · Added zero-reference CI guard `scripts/check_no_kentucky_ai.py` across code, tests, docs, CI workflows, MCP, and all 17 locale catalogs | **DONE** | `scripts/check_no_kentucky_ai.py` (`0` violations outside legal notices) + `cargo test --features updater` (`56/56`) + `mcp/test/unit` (`84/84`) + Vite `npm run build` + `check_paid_code` / `check_i18n_strings` / `check_doc_links` + full backend pytest & Chromium UI audit |
| **M12 — `agy` CLI Model Auto-Recovery + App-Wide Metric Dimensions (`v1.4.1`)** | Fixed `backend/agent_runtime/cli_provider.py` so `agy` omits `--model` for Vertex REST API IDs (`gemini-2.5-flash`, `claude-*@*`, etc.) and automatically recovers from `invalid model selection ... Available models: ...` by retrying without `--model` or selecting & caching a valid advertised model across both `.create()` and `.stream()`; added `AGY_CLI_MODELS` (`agy-default`) in `google_ai_account.py` & `provider_settings.py` · Switched app-wide default units to **metric** (`m`, `m²`, `m³`, `mm`) across `settings.py`, `WorksheetModel`, `pipeline.py`, `export_units.py`, `canvas_export.py`, `room_export.py`, `takeoff_export.py`, `overlap_api.py`, `TakeoffCanvas.jsx` (w/ `spline_units_v2` migration & `units_explicit` guard), `MoreSettings.jsx`, `Library.jsx`, `EstimatingControls.jsx`, `ConditionLibraryPanel.jsx` · Converted hardcoded imperial dimensions to metric-aware formatting in `cvSuite.js` / `CvSuite.jsx` / `CvSuitePanel.jsx` (Walls `m` & `m²`, Wall height input in `m`, WallSection `mm` & `mm o.c.`, WindowElevation `m`/`mm`, Doors `mm`), `drawnDoors.js` / `DoorsPanel.jsx`, `View3D.jsx`, `RunPickPanel.jsx`, `ManualPreviewCard.jsx`, `AddConditionDialog.jsx`, `TakeoffsPanel.jsx`, `RevisionsPanel.jsx`, and all 17 locale catalogs | **DONE** | `175/175` backend metric/export/CLI/vision pytest tests + ALL `scripts/test_*.mjs` suites + `i18n ok` + `cargo test --no-default-features` + `semver_check.py 1.4.1` + `check_no_kentucky_ai.py` (`0` violations) + Live Chromium verification |

---

## 3. Architecture & File Inventory

### A. Pure-Python MEP Calculation Engine (`backend/mep_engine/`)
Framework-free, strict SI internal quantities (`units.py`), dual `snake_case` + Dart `camelCase` API parity:
- **Core & Geometry:** `units.py`, `hydraulics.py`, `pressure_field.py`, `geometry/building.py` (`BuildingLevels` w/ `ground_index` basement datum, `MountingHeights`), `geometry/calibration.py`, `geometry/structural_grid.py`, `geometry/run_straighten.py`, `geometry/clash.py` (3D capsule + 15-axis SAT OBB clash & clearance detector).
- **Standards (`// VERIFY` Honesty Surface Intact):** `standards/profile.py` (`StandardsProfile` ABC), `sni.py`, `puil.py`, `ventilation.py`, `products.py`, `us_ipc_nec.py` (`IpcWaterDrainageProfile`, `Ashrae62VentilationProfile`, `NecElectricalProfile`, `get_standards_bundle`).
- **Network & Document:** `network/network.py` (`NetNode` w/ `Point2D` + `z_offset_m`, `NetEdge`, `Network`, 10 `ServiceType`s), `run_chain.py`, `oriented_paths.py`, `biconnected.py`, `hardy_cross.py`, `pressure_solve.py`, `hot_water_pressure.py`, `duct_static.py`, `zoning.py`, `connectivity.py`, `document/schema.py`, `document/mechx_import.py`.
- **32 Mechanical / Plumbing / Fire / HVAC / BOM Sizing Modules (`sizing/`):** `network_sizing.py` (`_ns_basics.py`, `_ns_roots.py`, `_ns_sanitary_vent.py`, `_ns_check_valves.py`), `water_supply_sizing.py`, `supply_design.py`, `drainage_sizing.py`, `drainage_advisory.py`, `storm_sizing.py`, `duct_sizing.py`, `grille_sizing.py`, `air_velocity.py`, `room_air.py`, `cooling_load.py`, `cooling_load_detailed.py`, `pump.py`, `fan.py`, `operating_point.py`, `pipe_optimizer.py`, `hot_water.py`, `water_heater.py`, `tank_fill.py`, `ejector.py`, `fire_sprinkler.py`, `fire_sprinkler_hydraulic.py`, `fire_standpipe.py`, `fire_index_friction.py`, `fire_pump_rating.py`, `fire_pump_suction.py`, `fire_water_reserve.py`, `fire_zones.py`, `sprinkler_feed_main.py`, `standpipe_outlet_pressure.py`, `bom.py`, `consumables.py`.
- **PUIL Electrical Suite (`electrical/`):** `catalog_data/{abb,chint,legrand,ls,mitsubishi,schneider,cables}.json` (534 parts), `catalog.py`, `cable_family.py`, `model.py`, `compute.py`, `sizing.py`, `fault.py`, `sources.py`, `supply_design.py`, `genset_backup.py`, `advanced_study.py`, `power_oneline.py`, `panel_results.py`, `results.py`, `topology.py`, `connectivity.py`, `control/{motor_flc,starting,starter,contactor,vfd,control_gear,pump_control}.py`, `earthing.py`, `electrode.py`, `busbar.py`, `lightning.py`, `spd.py`, `harmonics.py`, `arc_flash.py`, `power_factor.py`, `metering.py`, `containment.py`, `enclosure.py`, `ups.py`, `bom.py`, `advanced_bom.py`, `costing.py`, `quotation.py`, `commercial_export.py`, `mep_sync.py`.
- **Orchestrator & Reports (`orchestrator/`, `report/`):** `project_solver.py` (`solve_project`), `mep_actions.py`, `design_issues.py`, `_feed.py`, `calc_report.py`, `electrical_calc_report.py`, `pdf_renderer.py` (ReportLab), `riser_tags.py`, `riser_layout.py`, `sld_layout.py`, `report_strings.py`, `report_blocks.py`, `number_format.py`.

### B. Unified Google/Claude AI, Multimodal Vision, Google Drive Backup, Auto-Updater & MEP/IFC Bridges (`backend/` & `desktop/src-tauri/`)
- `ai_features.py` & `ai_account_api.py` (`AiFeatureError`, `AiSignInRequired`, `vision_json()` multimodal JSON extractor for Claude/Gemini, `/api/ai/{account,extensions,added-models}`, `/api/account/*` browser/OAuth routes)
- Multimodal Vision Takeoff Adapters (`views_vlm.py`, `price_list_reader.py`, `door_detect.py`, `plan_models.py`, `floor_model.py`) using `ai_features.vision_json()` with free local vector/OCR fallbacks when signed out
- `cloud_backup.py` & `workspace_export_api.py` (Google Drive API v3 resumable workspace zip backup to `"IBK-openBIM Backups"` folder, SHA-256 checksum verification, snapshot retention pruning, Download & Restore preview)
- `cli_auth_bridge.py`, `agent_runtime/cli_provider.py`, & `antigravity_connector.py` (Zero-config 1-click browser sign-in for Google/Gemini via `agy`/`gcloud`/OAuth and Claude via `claude auth login` with official CLI bootstrap, Anthropic-compatible `CliProviderClient` streaming/tool-use/vision adapter, 1-click Google Antigravity `~/.gemini/config/mcp_config.json` connector, and Windows `\\?\` verbatim path stripping across `paths.rs`, `platform_compat.py`, `mcp_api.py`, and `claude_desktop.py`)
- `github_updater.py` + `desktop/src-tauri/src/{updates.rs,shell.rs,launcher.rs}` (Startup GitHub Releases auto-update checker `/api/app/update/{status,check,download}`, SHA-256 + byte-size verified streaming installer download, signed Tauri `latest.json` updater + `/__otp_desktop/install-downloaded-update` installer handoff, branded `IBK-openBIM` / `com.ibk.openbim` preserving `OpenTakeoff` local workspace continuity)
- `google_ai_account.py` & `agent_runtime/vertex_provider.py` (Always-on Google Sign-In OAuth 2.0 loopback PKCE w/ `drive.file` scope + 1-click local `gcloud` ADC / Gemini CLI detection, Cloud Resource Manager project discovery w/ `x-goog-user-project`, `SealedStore` encrypted config & session, and zero-dependency `httpx` Vertex AI Gemini `2.5`/`3` + Anthropic Claude `4.5`/`3.7` adapter; zero API keys)
- `local_plan_indexer.py`, `local_spec_indexer.py`, & `plan_indexer_client.py` (100% local on-device Plan, Project Record & CSI Specification Book Indexer with zero external cloud upload/polling)
- `mep_ifc/arch_import.py`, `mep_ifc/mep_import.py`, `mep_ifc/ifc_export.py`, `mep_ifc/mesh_cache.py`
- `mep_api.py`, `mep_ifc_api.py`, `mep_estimating_bridge.py`, `mep_plan_bridge.py`, `mep_mcp_tools.py`, `dwg_converter.py`, `cad_to_pdf.py`, `money.py`, `suites/registry.py`

### C. React 2D MEP Suite, Google Drive Backup UI, Top-Bar GitHub Updater, 1-Click Google & Claude Sign-In + Antigravity MCP UI (`frontend/src/`)
- `hooks/useAiAccount.js` & `lib/aiAccess.js` (`/api/ai/extensions`, `/api/ai/added-models`, live Google/Claude AI readiness)
- `pages/Settings.jsx` (Upgraded **Google Drive Backup** card w/ `"IBK-openBIM Backups"` folder status, nightly schedule & hour controls, Back up now, SHA-256 verified snapshot list, Download & Restore triggers, and `/marketplace` -> `/settings#account-ai` redirect)
- `lib/appUpdater.js`, `components/AppUpdateButton.jsx`, `pages/About.jsx` (Startup GitHub Releases update check + top-bar manual **`Update to vX.Y.Z`** / **`Updating vX.Y.Z (N%)`** / **`Restart to update · vX.Y.Z`** button)
- `lib/browserSignIn.js`, `components/assistant/{Assistant.jsx,Composer.jsx}`, `components/{AccountAiTab.jsx,AccountChip.jsx,FirstRunAccount.jsx,PaidFeatureLocked.jsx,Shell.jsx}` (Side-by-side 1-click **`Sign in with Google (Gemini)`** & **`Sign in with Claude`** browser sign-in, Google Drive Backup scope note, and 1-click **`Google Antigravity`** MCP card alongside Claude Desktop, ChatGPT, and Claude Code)
- `locales/id.json` + `i18n/index.js` (`Bahasa Indonesia` + 100% parity across all 17 locale JSONs, zero legacy platform strings)
- `suites/mep/` + `lib/scene3dMep.js` + `suites/mep/editor3d/` + `components/View3D.jsx` (`Takeoff 3D` | `MEP 3D Authoring & BIM` switcher)

---

## 4. Verification & Packaging Commands

```bash
# 1. Zero-legacy guard + Repo hygiene
python3 scripts/check_no_kentucky_ai.py
python3 scripts/check_paid_code.py
node scripts/check_i18n_strings.mjs
node scripts/check_doc_links.mjs
bash scripts/leak_scan.sh

# 2. Backend AI, Vision, Google Drive Backup, Local Indexer, MEP & Golden Oracles
cd backend
PYTHONPATH=. python3 -m pytest \
  tests/test_ai_account_and_features.py \
  tests/test_cloud_backup.py \
  tests/test_google_vertex_ai.py \
  tests/test_local_plan_indexer.py \
  tests/test_views_vlm.py \
  tests/test_door_detect.py \
  tests/test_plan_models.py \
  tests/test_floor_model.py \
  tests/test_price_list_reader.py \
  tests/test_mep_*.py \
  tests/test_suites.py \
  tests/test_paid_code_removed.py \
  tests/test_no_server_ai_keys.py -q

# 3. Frontend Vite Build + All Node Suites + MCP + Desktop Rust
cd ..
(cd frontend && npm run build)
for f in scripts/test_*.mjs; do node "$f"; done
node --test mcp/test/unit/*.test.mjs
(cd desktop/src-tauri && cargo test --no-default-features && cargo test --features updater --lib)
python3 desktop/scripts/semver_check.py 1.4.0
pytest desktop/scripts/ -q

# 4. Refresh desktop/requirements.lock before tagging a release if Python deps change:
bash desktop/scripts/lock-python.sh
```

