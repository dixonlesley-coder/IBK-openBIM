# Working on IBK-openBIM

Notes for people and coding agents contributing to this repository.

## Layout

- `backend/` — FastAPI app (`main.py` and routers), Python 3.12. Tests in `backend/tests/` (pytest).
- `frontend/` — React + Vite app; `npm run build` writes into `backend/static/`.
- `mcp/` — the MCP server and the Node engines the backend runs (`mcp/scripts/engine_cli.mjs`).
- `e2e/` — browser scripts (Playwright) against a running app.
- `scripts/` — developer tools and the Node unit suites (`scripts/test_*.mjs`).

## Local-first AI and reading architecture

This repository is the locally run IBK-openBIM app (AGPL-3.0-only). All AI, plan indexing, spec indexing, vision models, and Google Drive backup run directly on the user's computer using the user's own Google Gemini (Vertex AI / `agy` / `gcloud` / OAuth PKCE) or Claude (`claude auth login`) sign-in (`backend/ai_features.py`, `backend/google_ai_account.py`, `backend/cli_auth_bridge.py`). Keep these invariants intact:

- Zero external marketplace or proprietary platform billing dependencies (`scripts/check_no_kentucky_ai.py` enforces this in CI).
- Free plan reading uses the on-device readers (`backend/os_reading.py` over `frontend/src/lib/os`, through `mcp/scripts/os_read_cli.mjs`, plus `backend/local_plan_indexer.py` and `backend/local_spec_indexer.py`). Keep upstream `frontend/src/lib/os` verbatim and adaptations outside `lib/os`.
- `scripts/paid_code_removed.txt` lists legacy proprietary reader files that stay out of this repository; `scripts/check_paid_code.py` (CI, `backend/tests/test_paid_code_removed.py`) fails if any of them come back.
- The MCP server serves every tool of the open-source server with its own arguments (`mcp/app/oscompat.js`, pinned list `mcp/app/os_tools.json`); `docs/MCP_PARITY.md` is the comparison (`npm run parity --prefix mcp -- --os <checkout>`) and `mcp/test/os_parity.e2e.test.mjs` fails when one is missing.
- Never add API keys, service tokens or private hostnames to the app.

## Harness Prompts & Domain Lessons

Whenever a takeoff, BIM, vision-indexing, scale, or BOQ reconciliation bug is fixed — or a new estimating edge case is learned — **always encode the distilled lesson into the relevant IBK-openBIM harness prompt(s) and suite guidance in the same change** (never leave fixes in code alone):

- Core chat/agent doctrine: `backend/agent_core/loop.py` (`SYSTEM`)
- On-demand measuring methods: `backend/takeoff_methods.py` (`KINDS`, `_FLOOR`, `_WALL_TILE`, `_DOORS_WINDOWS`, `_MASONRY_WALLS`, `_STRUCTURAL_BOQ`, `_GENERAL`)
- Vision / indexing / scale / finish / rebar prompts: `backend/local_plan_indexer.py`, `backend/auto_scale.py`, `backend/detail_finishes.py`, `backend/rebar_details.py`
- Trade suite guidance: `backend/suites/*/__init__.py` and `backend/suites/flooring/takeoff_guidance.py`

Keep prompt additions concise, general (no project-specific hardcodes), and covered by regression assertions in `backend/tests/test_harness_prompts.py`.

## Docs and pictures

- `docs/README.md` is the index; keep it current when you add or remove a doc.
- The agent wiki lives in `mcp/app/wiki.js`; after editing it run `node scripts/export_wiki.mjs` to refresh
  `docs/AGENT_WIKI.md`.
- README pictures are captures of the real app on public bid sets (`docs/img/workflow/`, `docs/img/app/`), never drawn
  or generated illustrations. Say how a capture was made (sped up, demo patches, placeholder prices) next to it, as
  `docs/demo/mt-orab-1129.md` does.

## Checks

```bash
(cd frontend && npm ci) && (cd mcp && npm ci)   # once per fresh clone or worktree
node scripts/check_node_packages.mjs           # names any `npm ci` still missing
cd backend && python -m pytest -q -n auto
(cd frontend && npm run build)
for f in scripts/test_*.mjs; do node "$f"; done
```

A fresh clone or `git worktree add` has no JavaScript packages: without them the Node suites stop on
`ERR_MODULE_NOT_FOUND` and a backend save of measured geometry refuses (the quantity ruler is Node). Install them first.

Run the checks that cover your change before opening a pull request, and follow
`.github/pull_request_template.md`. Do not weaken a test to make it pass.

## Data

Use fictional fixtures. No customer drawings, vendor prices, real company or person names, credentials or keys in
code, tests, fixtures or documentation.
