# HANDOFF.md — IBK-openBIM: iSystem MEP Specialty + Bidirectional IFC4 + Full 3D Authoring + Local Plan Indexer + 1-Click Google (Gemini) & Claude Browser Sign-In + Antigravity MCP + GitHub Auto-Updater

> **Status: ALL 10 MILESTONES (M1 → M10) COMPLETE & VERIFIED (`v1.3.0`)**
> Updated after every milestone so any engineer or coding agent can verify, extend, or package the integrated platform with zero lost context.

---

## 1. Executive Summary & Repositories

- **Canonical GitHub Repository:** `https://github.com/dixonlesley-coder/IBK-openBIM` (integrated OpenTakeoff AGPL-3.0 base + iSystem MEP Specialty + Bidirectional IFC4 + Full 3D Authoring + 100% Local On-Device Plan & Spec Indexer + 1-Click Google (Gemini) & Claude Browser Sign-In + 1-Click Google Antigravity MCP Connector + Signed GitHub Releases Auto-Updater: Python 3.12 FastAPI + React 19 / Vite 8 / Three.js 0.186 + Tauri 2 + Node MCP Server)
- **Local Checkout:** [`/home/antigravity/opentakeoff`](file:///home/antigravity/opentakeoff)
- **Developer Architecture Guide:** [`docs/MEP_SPECIALTY.md`](file:///home/antigravity/opentakeoff/docs/MEP_SPECIALTY.md)

---

## 2. Milestone Completion Ledger

| Milestone | Scope Delivered | Status | Verification Gate |
| :--- | :--- | :---: | :--- |
| **M1 — Core & M+P+Fire+HVAC Engine, `.mechx` & Estimate Bridge** | Dart golden oracles (5 buildings + formula tables) · Pure-Python SI `units`, `hydraulics`, `pressure_field`, `geometry`, `standards` (SNI/ventilation/products w/ `// VERIFY` flags), `network` solvers, `.mechx` schema/importer, 32 sizing modules, `project_solver.py`, `mep_api.py`, `mep_estimating_bridge.py` (`isystem_mep_v1` pending `buildup` rows + IDR/USD formatting) | **DONE** | `99/99` Wave 1 core/network/sizing tests + `64/64` `test_mep_oracle_parity.py` (all 5 buildings × 12 oracle sections) + `39/39` `test_mep_api_estimating.py` |
| **M2 — PUIL Electrical Engine, MEP Duty Sync & Calc Reports** | Full PUIL Electrical Engine (`mep_engine/electrical/` + 7 JSON vendor catalogs, 534 parts) · `mep_sync.py` (booster/transfer/fire/jockey/recirc pumps, water heaters, fans, AC units -> electrical ways w/ auto-FRC & vertical legs) · Unified M+E+P+Fire Markdown & ReportLab PDF Calc Reports + Riser & Electrical SLD JSON Layouts (`mep_engine/report/`) | **DONE** | `51/51` `test_mep_electrical_oracle.py` & `test_mep_elec_foundation.py` + `49/49` `test_mep_reports.py` |
| **M3 — React 2D MEP Canvas, Inspector, 4 Views & Bahasa Indonesia (`id`)** | `frontend/src/suites/mep/` (`MepCanvasOverlay`, `MepHeatmapOverlay` [View #1], `MepInspector` w/ `ResultCard`s & Push-to-Estimate, `MepWorkspaceStage` `#mep` stage, `MepBuildingTab`, `MepRiserTab` [View #2], `MepElectricalSldTab` [View #3], `MepIssuesTab` [View #4]) + `frontend/src/locales/id.json` (Bahasa Indonesia + 100% `es`/`fr` parity) | **DONE** | `389+/389+` assertions across all `scripts/test_*.mjs` (incl. `test_i18n.mjs` & `test_mep_frontend_2d.mjs`) + clean Vite `npm run build` (`1,368` modules, `0` errors) |
| **M4 — Bidirectional IFC4 (`IfcOpenShell`) & Full 3D Authoring Mode** | `backend/mep_ifc/` (`arch_import.py`, `mep_import.py`, `ifc_export.py` w/ `Pset_iSystem_*`, `mesh_cache.py` per-storey Y-up `.glb` + 1.2m cut PDFs) · `mep_ifc_api.py` · 3D Clash Engine (`mep_engine/geometry/clash.py`) · Three.js Full 3D Authoring (`scene3dMep.js`, `suites/mep/editor3d/{Mep3DAuthoringView.jsx,workPlane3d.js,routing3d.js,sectionBox3d.js}`, `View3D.jsx` toggle) | **DONE** | `6/6` `test_mep_ifc_clash.py` (`IfcOpenShell` round-trip, GLB, 2D cut PDF, beam/pipe clash & `-0.45m` Z-duck clearance) + `108/108` `test_scene3d_mep.mjs` |
| **M5 — Plan-to-MEP AI Bridge, 22 MCP Tools & Windows Packaging** | `backend/mep_plan_bridge.py` (`linear_networks`, `grids`, `riser_diagrams`, `symbol_sweep` -> idempotent pencil MEP) · `backend/mep_mcp_tools.py` (22 read/pencil/BIM/solve tools in `agent_tools.py` & `mcp/app/catalog.snapshot.json`) · Offline Windows `ODAFileConverter` (`dwg_converter.py` + `cad_to_pdf.py`) · `requirements.txt` & `desktop/requirements-desktop.in` | **DONE** | `10/10` `test_mep_mcp_plan_dwg.py` + `259/259` OpenTakeoff MCP/security/license/CAD/paid-gate pytest suites + `110/110` `mcp/test/unit/*.mjs` + `1/1` `os_parity.e2e.test.mjs` + `12/12` desktop release/lock tests |
| **M6 — 2D Advanced Actions, US IPC/NEC Profile, Live WebGL E2E & CI Workflows** | `geometry/run_straighten.py` + `orchestrator/mep_actions.py` (`straighten`, `auto-place-terminals`, `duplicate-floor` + 2D Straighten preview bar & Grid tool `A`) · Pluggable US/International `standards/us_ipc_nec.py` (`sni_puil` + `us_ipc_nec`) · Live Chromium + WebGL 2.0 E2E (`e2e/mep-ifc4-3d-e2e.mjs`) · Updated `.github/workflows/{ci,desktop}.yml` & `docs/MEP_SPECIALTY.md` | **DONE** | `16/16` `test_mep_us_profile.py` & `test_mep_actions_straighten.py` + Live Chromium/WebGL 2.0 `e2e/mep-ifc4-3d-e2e.mjs` (`0 pageerrors`) + `check_doc_links.mjs` + `leak_scan.sh` + `check_paid_code.py` |
| **M7 — 100% Local On-Device Plan & Spec Indexer (Zero `kentucky.ai` Registration)** | `backend/local_plan_indexer.py` (drawing pages, sheet titles/numbers, scales, schedules/tables, rooms, tags, callouts, legends, WASM door swings, optional local ONNX OCR, search units, `opentakeoff.project_record.v1` synthesis & refresh, local `query-table`/`page-text`/`page-ocr` query answering) · `backend/local_spec_indexer.py` (local CSI MasterFormat `Generation` builder) · Seamless default-on `OTP_LOCAL_PLAN_INDEXER=1` routing across `ka_account.py`, `kentucky_ai.py`, `plan_reading.py`, `plan_indexer_client.py`, and `served_reading.py` (desktop `OTP_DESKTOP=1` & MCP require zero Kentucky AI sign-in) | **DONE** | `3/3` full E2E `test_local_plan_indexer.py` (`0` outbound calls to `kentucky-ai.com`) + `110/110` upstream plan-index/served-reading/paid-gate/kentucky-ai/os-free-readers tests + `check_paid_code: 0 problem(s)` |
| **M8 — Google Sign-In & Google Cloud Vertex AI (Gemini & Claude, Zero Kentucky AI, Zero API Keys)** | `backend/google_ai_account.py` (default-on `OTP_GOOGLE_AI=1`, loopback PKCE OAuth 2.0 + 1-click local `gcloud` ADC / Gemini CLI detection & sign-in, Cloud Resource Manager project discovery, `SealedStore` encrypted config/session, zero API keys) · `backend/agent_runtime/vertex_provider.py` (zero-dependency `httpx` Anthropic-compatible `.messages.create()` & `.messages.stream()` adapter for Vertex AI Gemini `2.5`/`3` w/ `thoughtSignature` replay + Vertex AI Claude `4.5`/`3.7` `:rawPredict`/`:streamRawPredict`) · Wired every AI call (`ka_account_api.py`, `kentucky_ai.py`, `provider_settings.py`, `provider_api.py`, `claude.py`, `llm.py`, `agent_core/loop.py`, `price_list_reader.py`, `views_vlm.py`, `floor_model.py`, `door_detect.py`, `plan_models.py`, `mailboxes/oauth.py`) · Replaced Kentucky AI across React UI (`Assistant.jsx`, `Composer.jsx`, `AccountAiTab.jsx`, `AccountChip.jsx`, `Shell.jsx`, etc.) & all 17 locale catalogs | **DONE** | `9/9` `test_google_vertex_ai.py` + `402/402` backend verification suite + `389/389` Node `scripts/test_*.mjs` suites + `i18n ok` (`10,992` keys, `0` hardcoded strings) + Live Chromium DOM audit (`0` `"Kentucky AI"` strings, `0` `pageerror`s) |
| **M9 — GitHub Releases Startup Auto-Update, Signed Tauri Updater & Top-Bar Update Button** | Configured minisign updater keypair (`TAURI_SIGNING_PRIVATE_KEY` in GitHub Secrets + `pubkey` in `tauri.conf.json`) for signed `latest.json` Tauri updates · Removed `app.kentucky-ai.com` from `desktop/src-tauri/src/updates.rs`, enabled 3s startup check + SHA-256-verified `/__otp_desktop/install-downloaded-update` installer handoff in `shell.rs` & `OTP_APP_VERSION` in `launcher.rs` · Created `backend/github_updater.py` (`/api/app/update/{status,check,download}`, startup warm-up, OS/arch asset matcher, SHA-256 + size verified streaming download & `pending.json`) · Added `frontend/src/lib/appUpdater.js`, `AppUpdateButton.jsx` (`data-testid="top-update-btn"` in workspace topbar & canvas toolbar), and `About.jsx` manual update card (`1.2.0`) | **DONE** | `58/58` Rust `cargo test --no-default-features` + `30/30` `test_github_updater.py`/`test_desktop_usage.py`/`test_security_headers.py` + `390/390` Node `scripts/test_*.mjs` suites (`test_app_updater.mjs`, `i18n ok` across `11,014` keys) + Live Chromium startup check against GitHub Releases (`Update to v1.1.0` rendered in topbar & canvas) |
| **M10 — 1-Click Browser Sign-In for Google (Gemini) & Claude + 1-Click Google Antigravity MCP Connector (`v1.3.0`)** | `backend/cli_auth_bridge.py` (cross-platform `agy`/`claude`/`gcloud` discovery, TTL-cached auth probes, official user-space auto-installers, and non-blocking browser sign-in job runner `/api/account/browser-signin` + `/api/account/cli-auth/{status,code,cancel}`) · `backend/agent_runtime/cli_provider.py` (Anthropic-compatible `.messages.create()`/`.messages.stream()` adapter for `claude` & `agy` w/ `--json-schema` tool_use & multimodal vision temp-file attachment) · Added `x-goog-user-project` header on Vertex AI & project discovery · `backend/antigravity_connector.py` (`/api/mcp/connect/antigravity` merging `~/.gemini/config/mcp_config.json` w/ atomic `.opentakeoff-backup-*` + `agy mcp add`) · Stripped Windows `\\?\` verbatim path prefix in Rust `paths.rs`, `platform_compat.py`, `mcp_api.py`, and `claude_desktop.py` · Updated `AccountAiTab.jsx`, `Assistant.jsx`, `AccountChip.jsx`, `PaidFeatureLocked.jsx`, `browserSignIn.js`, & all 17 locale catalogs (`11,046` keys) | **DONE** | `59/59` Rust `cargo test --no-default-features` + `118/118` backend integration pytest tests (`test_antigravity_mcp.py`, `test_cli_browser_auth.py`, `test_google_vertex_ai.py`, `test_claude_desktop.py`, `test_mcp_api.py`) + `391/391` Node `scripts/test_*.mjs` suites (`test_browser_signin_ui.mjs`, `i18n ok` across `11,046` keys) + Live Chromium DOM & screenshot audit (`0` `\\?\` prefixes, `0` `"Kentucky AI"`, `0` `pageerror`s) |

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

### B. GitHub Auto-Updater, 1-Click Google (Gemini) & Claude Sign-In, Antigravity MCP, Bidirectional IFC4, Local Plan/Spec Indexer & Backend Bridges (`backend/` & `desktop/src-tauri/`)
- `cli_auth_bridge.py`, `agent_runtime/cli_provider.py`, & `antigravity_connector.py` (Zero-config 1-click browser sign-in for Google/Gemini via `agy`/`gcloud`/OAuth and Claude via `claude auth login` with automatic official user-space CLI bootstrap if missing, Anthropic-compatible `CliProviderClient` streaming/tool-use/vision adapter, 1-click Google Antigravity `~/.gemini/config/mcp_config.json` connector, and Windows `\\?\` verbatim path stripping across `paths.rs`, `platform_compat.py`, `mcp_api.py`, and `claude_desktop.py`)
- `github_updater.py` + `desktop/src-tauri/src/{updates.rs,shell.rs,launcher.rs}` (Startup GitHub Releases auto-update checker `/api/app/update/{status,check,download}`, SHA-256 + byte-size verified streaming installer download, signed Tauri `latest.json` updater + `/__otp_desktop/install-downloaded-update` clean server-shutdown installer launcher)
- `google_ai_account.py` & `agent_runtime/vertex_provider.py` (Google Sign-In OAuth 2.0 loopback PKCE + 1-click local `gcloud` ADC / Gemini CLI detection, Cloud Resource Manager project discovery w/ `x-goog-user-project`, `SealedStore` encrypted config & session, and zero-dependency `httpx` Vertex AI Gemini `2.5`/`3` + Anthropic Claude `4.5`/`3.7` adapter; zero API keys and zero `kentucky-ai.com` calls)
- `local_plan_indexer.py` & `local_spec_indexer.py` (100% local on-device Plan, Project Record & CSI Specification Book Indexer, `OTP_LOCAL_PLAN_INDEXER=1` default, wired into `ka_account.py`, `kentucky_ai.py`, `plan_reading.py`, `plan_indexer_client.py`, and `served_reading.py`)
- `mep_ifc/arch_import.py`, `mep_ifc/mep_import.py`, `mep_ifc/ifc_export.py`, `mep_ifc/mesh_cache.py`
- `mep_api.py` (`/api/mep/suites`, `/api/projects/{id}/mep`, `/import-mechx`, `/export-mechx`, `/solve`, `/sync-duties`, `/seed-from-takeoff`, `/push-estimate`, `/import-pricelist`, `/export/calc-report`, `/actions/{straighten,auto-place-terminals,duplicate-floor}`)
- `mep_ifc_api.py` (`/api/projects/{id}/mep/ifc/{import-arch,import-mep,export,storeys,storeys/{idx}.glb}`, `/api/projects/{id}/mep/clashes`)
- `mep_estimating_bridge.py` (`isystem_mep_v1` pending `buildup` projection to CSI Div 21/22/23/26 Conditions + IDR/USD pricelist import)
- `mep_plan_bridge.py` (`linear_networks.py`, `grids.py`, `riser_diagrams.py`, `symbol_sweep` -> pencil MEP topology)
- `mep_mcp_tools.py` (22 MCP & Assistant tools registered across `agent_tools.py` & `agent_core/registry.py`)
- `dwg_converter.py` + `cad_to_pdf.py` (offline Windows `ODAFileConverter` auto-detection for `.dwg` uploads)
- `money.py` (IDR `Rp` & USD `$` formatting), `suites/registry.py` (`MEP_DEFINITIONS`, `mep_catalog()`), `suites/{hvac,fire_protection}/__init__.py`

### C. React 2D MEP Suite, Top-Bar GitHub Updater, 1-Click Google & Claude Browser Sign-In + Antigravity MCP UI, Bahasa Indonesia & Full 3D Authoring Mode (`frontend/src/`)
- `lib/appUpdater.js`, `components/AppUpdateButton.jsx`, `pages/About.jsx` (Startup GitHub Releases update check + top-bar manual **`Update to vX.Y.Z`** / **`Updating vX.Y.Z (N%)`** / **`Restart to update · vX.Y.Z`** button on every workspace page & Takeoff/MEP Canvas)
- `lib/browserSignIn.js`, `components/assistant/{Assistant.jsx,Composer.jsx}`, `components/{AccountAiTab.jsx,AccountChip.jsx,FirstRunAccount.jsx,PaidFeatureLocked.jsx,Shell.jsx}` (Side-by-side 1-click **`Sign in with Google (Gemini)`** & **`Sign in with Claude`** browser sign-in with live browser progress/code banner, collapsed Vertex AI/custom OAuth `<details>`, and 1-click **`Google Antigravity`** MCP card alongside Claude Desktop, ChatGPT, and Claude Code)
- `locales/id.json` + `i18n/index.js` (`Bahasa Indonesia` + 100% `en`/`es`/`fr` key completeness across `11,046` keys)
- `suites/mep/`: `mepApi.js`, `mepGeometry.js`, `useMepCanvas.js`, `mepStyles.css`, `MepCanvasOverlay.jsx` (with Straighten preview & Grid tool `A`), `MepHeatmapOverlay.jsx` (View #1), `MepInspector.jsx` (with `ResultCard`s, Auto-Place Diffusers, and Push BOM to Estimate), `MepWorkspaceStage.jsx`, `MepBuildingTab.jsx`, `MepRiserTab.jsx` (View #2), `MepElectricalSldTab.jsx` (View #3), `MepIssuesTab.jsx` (View #4)
- `lib/scene3dMep.js` + `suites/mep/editor3d/{Mep3DAuthoringView.jsx,workPlane3d.js,routing3d.js,sectionBox3d.js}` + `components/View3D.jsx` (`Takeoff 3D` | `MEP 3D Authoring & BIM` switcher)

---

## 4. Verification & Packaging Commands

```bash
# 1. All Python Google Sign-In / Vertex AI, Local Plan/Spec Indexer, MEP, Golden Oracles (5 buildings x 12 sections), US Profile, Actions, Electrical, IFC4/Clash, MCP & OpenTakeoff Regression Suites
cd backend
PYTHONPATH=. python3 -m pytest \
  tests/test_google_vertex_ai.py \
  tests/test_local_plan_indexer.py \
  tests/test_mep_*.py \
  tests/test_suites.py \
  tests/test_project_suite_capabilities.py \
  tests/test_trade_cost_codes.py \
  tests/test_mcp_catalog_snapshot.py \
  tests/test_paid_code_removed.py \
  tests/test_no_server_ai_keys.py -q

# 2. Frontend Vite Build + All 3D/2D/i18n Node Suites + MCP Server Parity + Live Chromium/WebGL E2E
cd ..
(cd frontend && npm run build)
for f in scripts/test_*.mjs; do node "$f"; done
node --test mcp/test/unit/*.mjs
node mcp/test/os_parity.e2e.test.mjs
OTP_PYTHON=$(which python3) node e2e/mep-ifc4-3d-e2e.mjs
python3 scripts/check_paid_code.py
node scripts/check_doc_links.mjs

# 3. Before cutting a Windows Tauri release installer (.exe / .msi):
# Refresh desktop/requirements.lock with wheel hashes for ifcopenshell & trimesh:
bash desktop/scripts/lock-python.sh
```
