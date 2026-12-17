# MEP Specialty Engineering, Bidirectional IFC4 BIM & 3D Authoring

OpenTakeoff includes an integrated **iSystem MEP Engineering Specialty** spanning pure-Python mechanical, plumbing, fire-protection, HVAC, and electrical solvers, bidirectional **IFC4 BIM** import/export, a **2D/3D CAD authoring suite**, **CSI MasterFormat estimating integration**, **22 MCP/assistant tools**, and **Bahasa Indonesia (`id`)** localization.

## 1. Architecture Overview

| Layer | Location | Responsibility |
| --- | --- | --- |
| **Pure-Python Solver Engine** | [`backend/mep_engine/`](../backend/mep_engine/) | Framework-free SI calculation engine (`units`, `hydraulics`, `pressure_field`, `geometry`, `standards`, `network`, 32 `sizing` modules, `electrical`, `orchestrator`, `report`) |
| **Bidirectional IFC4 & Mesh Cache** | [`backend/mep_ifc/`](../backend/mep_ifc/) | Architectural IFC2x3/IFC4/IFC4x3 import, site/unit normalization, per-storey Y-up `.glb` meshes, 1.2 m floor cut PDFs, swept-solid IFC4 export (`Pset_iSystem_*`), and MEP IFC re-import |
| **REST & Estimating Bridges** | [`backend/mep_api.py`](../backend/mep_api.py), [`backend/mep_ifc_api.py`](../backend/mep_ifc_api.py), [`backend/mep_estimating_bridge.py`](../backend/mep_estimating_bridge.py) | Crash-safe `mep_model.json` persistence (optimistic `rev` locking), SI scale bridging, BOM-to-Condition `isystem_mep_v1` pending buildup projection, IDR/USD formatting |
| **Plan Extraction & MCP Tools** | [`backend/mep_plan_bridge.py`](../backend/mep_plan_bridge.py), [`backend/mep_mcp_tools.py`](../backend/mep_mcp_tools.py) | Local vector/grid/riser/symbol extraction into reviewable pencil MEP elements + 22 read/pencil/BIM/solve tools for MCP & in-app assistant |
| **2D MEP Suite & 4 Views** | [`frontend/src/suites/mep/`](../frontend/src/suites/mep/) | 2D MEP Canvas overlay (`MepCanvasOverlay`), Live Pressure Heatmap (`MepHeatmapOverlay`), Inspector + BOM Push (`MepInspector`), and `#mep` Workspace Stage (Building, Riser SVG, Electrical SLD SVG, Design Issues & `// VERIFY`) |
| **3D MEP Authoring & BIM** | [`frontend/src/lib/scene3dMep.js`](../frontend/src/lib/scene3dMep.js), [`frontend/src/suites/mep/editor3d/`](../frontend/src/suites/mep/editor3d/) | Three.js WebGL 2.0 3D authoring mode inside `View3D` with work-plane snapping, X/Y/Z axis-locked routing, auto-tee splitting, 6-plane section box, and 4 color modes (`service`, `pressure`, `velocity`, `issues`) |
| **Offline DWG Converter** | [`backend/dwg_converter.py`](../backend/dwg_converter.py), [`backend/cad_to_pdf.py`](../backend/cad_to_pdf.py) | Offline `ODAFileConverter` auto-detection (`ODA_CONVERTER`, `{app_dir}/oda/`, Windows Program Files, `PATH`) converting `.dwg` to `.dxf` -> calibrated vector PDF |
| **Local On-Device Plan & Spec Indexer** | [`backend/local_plan_indexer.py`](../backend/local_plan_indexer.py), [`backend/local_spec_indexer.py`](../backend/local_spec_indexer.py) | 100% local, offline drawing & CSI specification book indexer (`OTP_LOCAL_PLAN_INDEXER=1` by default) requiring zero external registration or remote sign-in |
| **Unified AI Features, Vision Adapters & Google Drive Backup** | [`backend/ai_features.py`](../backend/ai_features.py), [`backend/views_vlm.py`](../backend/views_vlm.py), [`backend/door_detect.py`](../backend/door_detect.py), [`backend/plan_models.py`](../backend/plan_models.py), [`backend/floor_model.py`](../backend/floor_model.py), [`backend/price_list_reader.py`](../backend/price_list_reader.py), [`backend/cloud_backup.py`](../backend/cloud_backup.py) | Signed-in Claude/Gemini multimodal vision extraction (`ai_features.vision_json()`) with free local vector/OCR fallbacks + Google Drive API v3 nightly/manual ZIP backups (`IBK-openBIM Backups`, SHA-256 verified Download & Restore) |
| **1-Click Google (Gemini) & Claude Browser Sign-In + Vertex AI** | [`backend/cli_auth_bridge.py`](../backend/cli_auth_bridge.py), [`backend/agent_runtime/cli_provider.py`](../backend/agent_runtime/cli_provider.py), [`backend/google_ai_account.py`](../backend/google_ai_account.py), [`backend/agent_runtime/vertex_provider.py`](../backend/agent_runtime/vertex_provider.py) | Zero-config 1-click browser sign-in for Google (`agy` / `gcloud` / OAuth PKCE w/ `drive.file` scope) and Claude (`claude auth login`) + Vertex AI Gemini `2.5`/`3` and Claude `4.5`/`3.7` with zero API keys |
| **1-Click Google Antigravity & Claude Desktop MCP Connectors** | [`backend/antigravity_connector.py`](../backend/antigravity_connector.py), [`backend/claude_desktop.py`](../backend/claude_desktop.py), [`backend/mcp_api.py`](../backend/mcp_api.py) | 1-click `~/.gemini/config/mcp_config.json` & Claude Desktop `.mcpb` / config merging with Windows `\\?\` verbatim path normalization across Rust & Python |
| **GitHub Releases Auto-Updater & Top-Bar Update Button** | [`backend/github_updater.py`](../backend/github_updater.py), [`desktop/src-tauri/src/updates.rs`](../desktop/src-tauri/src/updates.rs), [`frontend/src/components/AppUpdateButton.jsx`](../frontend/src/components/AppUpdateButton.jsx) | Startup GitHub Releases version checker, signed Tauri `latest.json` in-place updater, SHA-256-verified installer downloader (`/__otp_desktop/install-downloaded-update`), and top-bar **`Update to vX.Y.Z`** manual update button across workspace & canvas views |

## 2. Persistence, Units & Coordinate Frames

- **Separate model file:** Engineered MEP topology is stored in `PROJECTS_DIR/<project_id>/mep_model.json` (schema `isystem.mep_model.v1`), never mixed into `annotations.json`, with optimistic concurrency (`expected_rev` -> HTTP `409 mep_model_conflict`).
- **Strict SI internals:** `backend/mep_engine` operates strictly in SI (`m`, `m/s`, `kPa`, `L/s`, `W`). IBK-openBIM sheet scales (`units_per_px` in ft/px at 2 rendered pixels per PDF point) are bridged at the API boundary via `meters_per_px = units_per_px * 0.3048`.
- **Ground-relative levels & 3D offsets:** `BuildingLevels` supports basements via `ground_index` (datum `0.00 m` at ground floor). Nodes support `z_offset_m` relative to floor/ceiling datum; `Three.js` renders in Y-up meters `(x_m, z_up_m, y_m)`.

## 3. Pluggable Standards & `// VERIFY` Honesty Contract

Standards parameters live behind [`backend/mep_engine/standards/profile.py`](../backend/mep_engine/standards/profile.py):
- Default Indonesian profiles (`SniProfile`, `PuilProfile`, `VentilationStandards`, `ProductTables`) cite SNI 03-7065, SNI 03-6572, SNI 03-3989, SNI 8153, and PUIL 2011 / IEC 60364.
- Pluggable US/International profile (`us_ipc_nec` in [`backend/mep_engine/standards/us_ipc_nec.py`](../backend/mep_engine/standards/us_ipc_nec.py)) supports IPC 2021, ASHRAE 62.1-2022, and NEC 2023 / NFPA 70.
- Every engineering assumption carries `StandardValue(value, unit, citation, verified, status, note)`. Unverified manufacturer or regional values surface explicitly in `verify_checklist`, `design_issues` (`is_verify: true`), calculation reports, and the `#mep/issues` tab, where engineers record auditable acknowledgements (`IssueAck`).

## 4. Bidirectional IFC4 & 3D Clash Engine

- **Architectural IFC Import** (`POST /api/projects/{id}/mep/ifc/import-arch`): Normalizes IFC2x3/IFC4/IFC4x3 units and site/building transforms (`IfcOriginTransform`), populates `BuildingLevels`, `IfcSpace` rooms, and `IfcGrid` axes, caches per-storey Y-up `.glb` shells and `obstacles.json`, and generates calibrated 1.2 m horizontal cut vector PDFs.
- **MEP IFC Import** (`POST /api/projects/{id}/mep/ifc/import-mep`): Parses `IfcPipeSegment`, `IfcDuctSegment`, equipment, and `IfcElectricDistributionBoard`, snapping endpoints within `50 mm` and marking external elements `reviewed: false` (pencil) for review.
- **Engineered MEP IFC4 Export** (`GET /api/projects/{id}/mep/ifc/export`): Writes IFC4 swept solids aligned back to the architect's world coordinates with `Pset_iSystem_Hydraulics`, `Pset_iSystem_Fire`, `Pset_iSystem_HVAC`, `Pset_iSystem_Electrical`, `Pset_iSystem_Compliance`, and `Pset_iSystem_Project`.
- **3D Clash & Clearance** (`POST /api/projects/{id}/mep/clashes`): Uses 3D capsule-segment and 15-axis SAT OBB intersection (`backend/mep_engine/geometry/clash.py`) to catch `clash-mep-structure`, `clash-mep-mep`, and clearance warnings while ignoring incident edges.

## 5. Estimating Bridge & Bilingual Reports

- **Push BOM to Estimate** (`POST /api/projects/{id}/mep/push-estimate`): Aggregates solved piping, ductwork, valves, fixtures, equipment, cables, breakers, panels, and consumables into CSI MasterFormat Conditions (`21 13 00`, `22 11 00`, `22 13 00`, `22 40 00`, `23 31 00`, `26 05 19`, `26 24 16`) as idempotent `isystem_mep_v1` pending `buildup` rows without touching manual estimator rows.
- **Calculation Reports** (`GET /api/projects/{id}/mep/export/calc-report?format=md|pdf&lang=bilingual|id|en`): Generates unified M+E+P+Fire Markdown and ReportLab PDF reports in English, Bahasa Indonesia, or bilingual format.

## 6. 100% Local On-Device Plan & Specification Indexer

- Enabled out-of-the-box (`OTP_LOCAL_PLAN_INDEXER=1` default) so desktop (`OTP_DESKTOP=1`), browser, and MCP connectors run offline without any external platform registration or remote API calls.
- **Drawing Sets** ([`backend/local_plan_indexer.py`](../backend/local_plan_indexer.py)): Combines the Node/pdf.js open-source sheet & graph readers (`mcp/scripts/os_read_cli.mjs`), `pypdfium2` + SHX vector stroke lettering, vector door-swing WASM detection, optional on-device ONNX PP-OCRv5 when models exist locally, schedule/legend parsers, search unit indexing, and local `opentakeoff.project_record.v1` entity/link composition (`uid = "local-on-device"`), populating every store consumed by `plan_indexer_client.store_result` and `served_reading` (`query-table`, `page-text`, `page-ocr`, `placed("doors")`).
- **CSI Specification Books** ([`backend/local_spec_indexer.py`](../backend/local_spec_indexer.py)): Parses native/OCR specification PDFs into validated `specifications.contracts.Generation` evidence trees via `specifications.structure.build` (CSI MasterFormat sections, `PART 1/2/3`, articles, clauses, cross-section references, and ASTM/NFPA/ASHRAE/ANSI standard citations).

## 7. 1-Click Browser Sign-In for Google (Gemini) & Claude + Antigravity MCP + Vertex AI (Zero API Keys)

- Enabled out-of-the-box (`OTP_GOOGLE_AI=1` default), powering AI features across the entire application (`Assistant`, AI takeoff, drawing/schedule/pricelist extraction, VLM sheet views, floor/door/plan AI tasks, and mailbox classification).
- **Zero-Config 1-Click Browser Sign-In (`POST /api/account/browser-signin`):** [`backend/cli_auth_bridge.py`](../backend/cli_auth_bridge.py) lets users click **`Sign in with Google (Gemini)`** or **`Sign in with Claude`** directly in `Settings › Account & AI` or the `Assistant` drawer with zero manual OAuth Client ID setup — automatically using installed or auto-bootstrapped official Google Antigravity (`agy`) / Google Cloud (`gcloud`) or Anthropic Claude (`claude auth login`) browser sign-in flows and routing completions, real-time streaming, `--json-schema` tool calls, and sheet images through [`backend/agent_runtime/cli_provider.py`](../backend/agent_runtime/cli_provider.py).
- **Enterprise Vertex AI & Custom Desktop OAuth PKCE:** [`backend/google_ai_account.py`](../backend/google_ai_account.py) and [`backend/agent_runtime/vertex_provider.py`](../backend/agent_runtime/vertex_provider.py) also support custom Desktop OAuth 2.0 PKCE S256 (`GOOGLE_OAUTH_CLIENT_ID`) and `gcloud` ADC (`x-goog-user-project` header) against **Google Cloud Vertex AI** for Gemini `2.5`/`3` and Vertex-hosted Claude `4.5`/`3.7`, tucked inside a collapsed `Advanced` section.
- **1-Click Google Antigravity MCP Connector & Clean Windows Paths:** [`backend/antigravity_connector.py`](../backend/antigravity_connector.py) (`GET/POST /api/mcp/connect/antigravity`) merges IBK-openBIM's bundled MCP server into `~/.gemini/config/mcp_config.json` (with atomic backups and `agy mcp add` snippets) while stripping Windows `\\?\` extended-length verbatim path prefixes across Rust ([`desktop/src-tauri/src/paths.rs`](../desktop/src-tauri/src/paths.rs)) and Python ([`backend/platform_compat.py`](../backend/platform_compat.py), [`backend/mcp_api.py`](../backend/mcp_api.py), [`backend/claude_desktop.py`](../backend/claude_desktop.py)).

## 8. GitHub Releases Auto-Updater & Top-Bar Update Button

- **Startup Check & Top-Bar Manual Update Button:** On launch, both the Tauri desktop shell (`OTP_UPDATE_FIRST_CHECK_S=3` in [`desktop/src-tauri/src/shell.rs`](../desktop/src-tauri/src/shell.rs), checking `latest.json` on GitHub Releases directly) and the local server ([`backend/github_updater.py`](../backend/github_updater.py) `/api/app/update/status`) check `dixonlesley-coder/IBK-openBIM` GitHub Releases.
- Whenever a newer version is published on GitHub, [`AppUpdateButton.jsx`](../frontend/src/components/AppUpdateButton.jsx) surfaces an **`Update to vX.Y.Z`** pill button at the top of every workspace page and the Takeoff/MEP Canvas toolbar. Clicking it either applies Tauri's cryptographically signed update (`/__otp_desktop/restart-to-update`) or streams the SHA-256-verified platform installer with live progress (`Updating vX.Y.Z (N%)`) and hands off to `/__otp_desktop/install-downloaded-update` (flushing canvas saves, stopping the backend cleanly, and running the installer). Users can also check manually at any time under **About** (`/about`).

## 9. Windows Desktop Packaging Notes

- [`desktop/requirements-desktop.in`](../desktop/requirements-desktop.in) declares `ifcopenshell>=0.8.0` and `trimesh>=4.0` alongside `backend/requirements.txt`. Before building offline desktop installers with `desktop/scripts/assemble-resources.ps1` or `desktop/scripts/assemble-resources.sh`, regenerate `desktop/requirements.lock` via `desktop/scripts/lock-python.sh` so PyPI wheel hashes for Windows `win_amd64`, macOS, and Linux are locked.
- For `.dwg` CAD uploads on Windows, bundle `ODAFileConverter.exe` under `{app_dir}/oda/` or install ODA File Converter into `Program Files` (no configuration required).

## 10. Verification Gates

```bash
# 1. Backend GitHub Updater, Google Vertex AI, Local Plan/Spec Indexer, MEP, Golden Oracle (5 buildings x 12 sections), IFC4/Clash & MCP/DWG suites
cd backend
PYTHONPATH=. python3 -m pytest tests/test_github_updater.py tests/test_google_vertex_ai.py tests/test_local_plan_indexer.py tests/test_mep_*.py tests/test_suites.py tests/test_project_suite_capabilities.py tests/test_trade_cost_codes.py tests/test_mcp_catalog_snapshot.py -q

# 2. Frontend build + Updater, 2D/3D MEP & i18n Node unit suites
cd ..
(cd frontend && npm run build)
node scripts/test_app_updater.mjs
node scripts/test_mep_frontend_2d.mjs
node scripts/test_scene3d_mep.mjs
node scripts/test_i18n.mjs

# 3. Live Chromium + WebGL 2.0 E2E (MEP stage, 2D canvas/heatmap, 3D WebGL, IFC4, PDF, id locale)
OTP_PYTHON=/opt/pyenv/versions/3.12.16/bin/python3 node e2e/mep-ifc4-3d-e2e.mjs

# 4. Documentation link integrity & paid-code guard
node scripts/check_doc_links.mjs
python3 scripts/check_paid_code.py
```
