# IBK-openBIM documentation

| You want to | Read |
| --- | --- |
| Install and use the app | The [README](../README.md); the app's own **Help → User guide** and **Take the tour** |
| See a real session, with what was measured and how it was recorded | [`demo/mt-orab-1129.md`](demo/mt-orab-1129.md) |
| Connect your own AI agent (Google Antigravity, Claude Code, Codex, Cursor, ...) | [`../mcp/README.md`](../mcp/README.md), then [`../mcp/MIGRATION.md`](../mcp/MIGRATION.md) if you used the 0.9 server |
| Know what an agent reads before it measures | [`AGENT_WIKI.md`](AGENT_WIKI.md) (the `takeoff://wiki` pages) |
| Understand the agent runtime | [`AGENT_ARCHITECTURE.md`](AGENT_ARCHITECTURE.md) |
| Know how plan reading and vision models work | [`PLAN_MODELS.md`](PLAN_MODELS.md) |
| Check the app against the 0.9 open-source app | [`MCP_PARITY.md`](MCP_PARITY.md), [`UI_PARITY.md`](UI_PARITY.md) |
| Move projects in or out | [`WORKSPACE_EXPORT.md`](WORKSPACE_EXPORT.md) |
| Work on MEP engineering, IFC4 BIM, 3D authoring & calculation solvers | [`MEP_SPECIALTY.md`](MEP_SPECIALTY.md) |
| Get help | [`../SUPPORT.md`](../SUPPORT.md) |
| Open an issue or a pull request | [`../CONTRIBUTING.md`](../CONTRIBUTING.md), the [PR template](../.github/pull_request_template.md) |
| Know the project's rules | [`../GOVERNANCE.md`](../GOVERNANCE.md), [`../CODE_OF_CONDUCT.md`](../CODE_OF_CONDUCT.md), [`../SECURITY.md`](../SECURITY.md) |
| Work on the code (people and agents) | [`../AGENTS.md`](../AGENTS.md) |

**Before 1.0.** Until Dec 1, 2026 the upstream repository held the browser app (`web/`), its server (`server/`) and the
takeoff protocol (`protocol/`), with their own guides and wiki. 1.0 replaced them with the desktop app. The old docs
are in git history at commit [`bcabadca`](https://github.com/dixonlesley-coder/IBK-openBIM/tree/bcabadca); old projects
import into IBK-openBIM.
