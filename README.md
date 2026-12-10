<div align="center">

<img src="docs/img/workflow/electrical-hero.gif" alt="The in-app Assistant placing electrical fixtures and conduit runs on a real public bid sheet (Mt. Orab Medical Office Building, E1.1) in the IBK-openBIM desktop app" width="100%">
<br><sub>Real run, not a mock-up: the Assistant taking off electrical on a public bid set. Idle frames cut.</sub>

<h3>Measure plans, take off MEP &amp; 3D BIM, build estimates, send bids.<br>Powered locally on your computer with your own Google Gemini or Claude sign-in.</h3>

<p>
<a href="https://github.com/dixonlesley-coder/IBK-openBIM/releases/latest"><img src="https://img.shields.io/badge/Download-Windows_·_macOS_·_Linux-0078D4?style=for-the-badge" alt="Download for Windows, macOS or Linux"></a>
&nbsp;
<a href="#your-ai-agent"><img src="https://img.shields.io/badge/npx_opentakeoff--mcp-0e1a2e?style=for-the-badge&logo=npm&logoColor=62d4dc" alt="Run the MCP server"></a>
</p>

<p>
<a href="https://github.com/dixonlesley-coder/IBK-openBIM/stargazers"><img src="https://img.shields.io/github/stars/dixonlesley-coder/IBK-openBIM?style=flat&logo=github&label=stars&color=62d4dc" alt="GitHub stars"></a>
<a href="https://github.com/dixonlesley-coder/IBK-openBIM/releases/latest"><img src="https://img.shields.io/github/v/release/dixonlesley-coder/IBK-openBIM?filter=v*&label=release&color=62d4dc" alt="Latest release"></a>
<a href="https://www.npmjs.com/package/opentakeoff-mcp"><img src="https://img.shields.io/npm/dm/opentakeoff-mcp?label=npm%20downloads&color=62d4dc" alt="npm downloads"></a>
<a href="https://github.com/dixonlesley-coder/IBK-openBIM/graphs/contributors"><img src="https://img.shields.io/github/contributors/dixonlesley-coder/IBK-openBIM?color=62d4dc" alt="Contributors"></a>
<a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0-0e1a2e.svg" alt="License: AGPL-3.0"></a>
<img src="https://img.shields.io/badge/languages-EN_·_ID_·_ES_·_FR-0e1a2e.svg" alt="Languages: English, Indonesian, Spanish, French">
</p>

<p>
<a href="#models-that-read-the-drawings"><b>Models</b></a> ·
<a href="#estimating-and-bidding"><b>Estimating &amp; bidding</b></a> ·
<a href="#ai-sign-in-and-local-indexing"><b>AI &amp; Indexing</b></a> ·
<a href="#your-ai-agent"><b>Your AI agent</b></a> ·
<a href="#everything-in-the-box"><b>Features</b></a> ·
<a href="#install"><b>Install</b></a> ·
<a href="#contributing"><b>Contributing</b></a>
</p>

</div>

<br>

## What it does

A **takeoff** is the measuring every construction bid starts with: how much wall, how much floor, how many doors and
fixtures, on which sheet, at what scale. IBK-openBIM does that job — across architectural, structural, and MEP trades with a 3D BIM / IFC4 viewer — and the estimate that follows it, on your own computer.

## See it run: one bid, five trades

Everything below is one real session on a public bid set (Mt. Orab Medical Office Building, 6 sheets), recorded on
Nov 29-30, 2026: company setup, the bid invite, scales, electrical, flooring, HVAC and framing takeoffs, then the
estimate and the proposal. Prices are placeholders and idle frames are cut.

<p align="center">
<a href="docs/img/workflow/full-workflow.mp4"><b>▶ Watch the full workflow (MP4)</b></a> ·
<a href="docs/demo/mt-orab-1129.md">What was measured, and how to check it</a>
</p>

<table>
<tr>
<td width="50%"><img src="docs/img/workflow/1-company-setup.webp" alt="Company setup: importing a price list during onboarding"><br><sub><b>1. Set up the company once:</b> trades, price list, labour, markups, letterhead.</sub></td>
<td width="50%"><img src="docs/img/workflow/2-bid-overview.webp" alt="The project overview: documents, takeoff, estimate and the checks before the bid goes out"><br><sub><b>2. Open the bid:</b> the checks that must pass before it goes out.</sub></td>
</tr>
<tr>
<td><img src="docs/img/workflow/4-electrical-assistant.webp" alt="The Assistant placing electrical fixtures on E1.1, explaining what it withheld"><br><sub><b>3. Take off:</b> the Assistant places shapes and says what it left out and why.</sub></td>
<td><img src="docs/img/workflow/6-flooring-assistant.webp" alt="Flooring finishes taken off on A9.1, coloured by finish tag"><br><sub><b>4. Every trade:</b> flooring by finish tag on A9.1.</sub></td>
</tr>
<tr>
<td><img src="docs/img/workflow/7-flooring-3d.webp" alt="3D view of the flooring takeoff: each finish a coloured slab"><br><sub><b>5. Check it in 3D:</b> the flooring takeoff stood up over the plan.</sub></td>
<td><img src="docs/img/workflow/10-proposal.webp" alt="The proposal compose screen with the internal-draft preview and the Assistant's review notes"><br><sub><b>6. Price and propose:</b> the Assistant's review catches open items before anything is sent.</sub></td>
</tr>
</table>

<details>
<summary><b>Every trade in 3D</b></summary>
<br>
<table>
<tr>
<td width="50%"><img src="docs/img/workflow/5-electrical-3d.webp" alt="3D view of the electrical takeoff: fixtures and conduit runs over the plan"><br><sub>Electrical: fixtures and 1,372.6 LF of conduit</sub></td>
<td width="50%"><img src="docs/img/workflow/7-flooring-3d.webp" alt="3D view of the flooring takeoff: each finish a coloured slab over the plan"><br><sub>Flooring: nine finishes by tag</sub></td>
</tr>
<tr>
<td><img src="docs/img/workflow/8-hvac-3d.webp" alt="3D view of the HVAC takeoff: duct runs and devices"><br><sub>HVAC: duct and devices</sub></td>
<td><img src="docs/img/workflow/9-framing-3d.webp" alt="3D view of the framing takeoff: stud walls standing on the plan"><br><sub>Framing: 1,056 LF of stud wall</sub></td>
</tr>
</table>
</details>

## Models that read the drawings

IBK-openBIM includes **on-device readers and built-in multimodal vision** powered by your own Google Gemini (Vertex AI)
or Claude sign-in. Each reader finds things on your plans, reads the schedules and legends that go with them, and hands
you a screen built for what it found. Finds land as suggestions: nothing is counted until you keep it, and anything in
a plan's existing (E) area is left out of the new work.

### Walls

<p align="center"><img src="docs/img/app/walls.webp" alt="The Walls panel on a real floor plan: walls coloured by type, 27 found, 16 typed from the legend, every wall listed with its confidence" width="100%"></p>

Every wall run on the sheet, typed from the set's own wall-type legend. Take off the **centreline** or **both faces**,
set the wall height for wall area, and anything the legend can't type waits for your answer instead of guessing.

### Doors

<p align="center"><img src="docs/img/app/doors.webp" alt="IBK-openBIM on a real floor plan: every door's swing in its hardware set's colour, matched to the door schedule" width="100%"></p>

Every swing on the plan in its **hardware set's colour**, matched row by row to the door schedule. Openings, frames
and leaves count separately, and each door's card shows its schedule row, its elevation and its hardware.

### Windows

<p align="center"><img src="docs/img/app/windows.webp" alt="The Windows panel on a real plan: each window boxed in its mark's colour, matched to the window schedule" width="100%"></p>

Each window boxed in its **mark's colour** and matched to the window schedule: size, sill and head, how it opens, and
how sure the detector is. A low-confidence find is asked about, never quietly counted.

<details>
<summary><b>Each find has its own card</b></summary>
<br>
<table>
<tr>
<td width="50%"><img src="docs/img/app/door-card.webp" alt="A door's card: its swing on the plan, the door drawn from its schedule row, size, material, frame, rooms and hardware set"></td>
<td width="50%"><img src="docs/img/app/wall-card.webp" alt="A wall's card: its run on the plan, its length and faces, and its wall type cut through from the legend"></td>
</tr>
</table>
</details>

## Estimating and bidding

The takeoff flows straight into the estimate, and the estimate into the bid, in the same app with no re-typing.

| | |
| --- | --- |
| **Estimate** | Company assemblies, price lists, labour rates and crews, waste rules and markups turn every measured quantity into cost. Import price lists, labour rates, vendor quotes and material lists, PDFs included |
| **Alternates** | Add-ons, deducts and alternates priced apart from the base bid, down to a single shape on the plan |
| **Bid** | Bid sheets (XLSX and PDF), bid summaries and proposals, ready to send. Every bid is kept as submitted, so you can see exactly what changed before the next one |
| **Bid board** | Bid dates, what's been sent, and what was won and lost. Bid invites from your mailbox land here with a one-click *Start a new job* |
| **Addenda & RFIs** | Record an addendum and see which sheet replaced which, matched by sheet number. Send RFIs and file the replies to the job |

## AI sign-in and local indexing

IBK-openBIM runs 100% locally on your computer with zero third-party platform subscriptions or per-call fees:

- **1-Click Google Gemini & Claude Sign-In.** Connect your existing Google account (Gemini via Vertex AI or local `agy`/`gcloud` CLI) or Claude (`claude auth login`) in **Settings → Account & AI** — no raw API keys required.
- **Local Plan & Spec Indexer.** Reads what the plans say and draw (sheet numbers and titles, search, printed scales, schedules, legends, room tags, callouts, revisions, and CSI spec books) locally on your machine.
- **Built-in Vision & Google Drive Backup.** Multimodal drawing analysis (floor, door, wall, window, plan reading) and optional Google Drive workspace backup use your own signed-in Google or Claude account directly.

## Your AI agent

<p align="center"><img src="docs/img/workflow/4-electrical-assistant.webp" alt="An agent working on E1.1: the banner reads Your AI agent is working, 241 suggestions wait for review, and the chat lists every tool call" width="100%"></p>
<p align="center"><sub>241 suggestions waiting as pencil on E1.1: nothing counts until you keep it.</sub></p>

IBK-openBIM's MCP server connects **Google Antigravity, Claude Code, Codex, Cursor, Claude Desktop, ChatGPT** or any MCP client to the
IBK-openBIM app on your computer: all 227+ of the Assistant's tools, under the same guards. Your agent runs on your own AI
subscription and we charge nothing for it. What it draws lands as pencil for your review, and estimate changes wait for
your approval in the app.

```bash
npx -y opentakeoff-mcp
```

In the app, open **Settings → Account & AI → Connect your own AI agent**, then add the server to your client as a stdio
server. Setup for each client and the full tool list: [`mcp/`](mcp/README.md).

## Everything in the box

<table>
<tr>
<td width="33%" valign="top">

**📐 Measure anything**<br>
Areas, lengths, counts and deductions with calibrated scales. Conditions with their own colours and hatches, and
running totals as you draw.

</td>
<td width="33%" valign="top">

**💲 Turn it into a bid**<br>
Company assemblies, price lists, labour rates, vendor quotes and waste rules, then estimates, bid sheets, proposals
and RFIs you can export.

</td>
<td width="33%" valign="top">

**📑 Read the documents**<br>
Schedules, legends, room tags, callouts, revisions and spec books, searchable and linked back to the sheet they came
from.

</td>
</tr>
<tr>
<td valign="top">

**💬 Ask about the job**<br>
An Assistant that cites the sheet and the line for every answer, and runs takeoffs you review before anything is
kept.

</td>
<td valign="top">

**🧊 MEP &amp; 3D BIM (IFC4)**<br>
Mechanical, electrical, plumbing &amp; fire protection specialty takeoff, clash detection, and bidirectional IFC4 3D models.

</td>
<td valign="top">

**🔒 Yours, on your machine**<br>
Plans, projects and prices stay on your computer. Nothing leaves it unless you switch it on.

</td>
</tr>
<tr>
<td colspan="3" align="center">

**🌐 In your language: English · Bahasa Indonesia · Español · Français** (and more). Switch language in Settings.

</td>
</tr>
</table>

## Install

**Windows, macOS (Apple silicon and Intel) and Linux:** take the installer for your system from the
[latest release](https://github.com/dixonlesley-coder/IBK-openBIM/releases/latest)
(`-setup.exe` / `.msi`, `.dmg`, `.AppImage` / `.deb`). It updates itself directly from GitHub Releases.

**Your AI agent:** `npx -y opentakeoff-mcp` (see [above](#your-ai-agent)).

<details>
<summary><b>From source</b> (Python 3.12 and Node 20+)</summary>

```bash
python3.12 -m venv backend/.venv && backend/.venv/bin/pip install -r backend/requirements.txt -r backend/requirements-dev.txt pytest
(cd frontend && npm ci && npm run build) && (cd mcp && npm ci)
export OTP_LOCAL=1 SPLINE_WORKSPACE=$HOME/OpenTakeoff \
       SPLINE_SESSION_SECRET=$(python3 -c 'import secrets;print(secrets.token_urlsafe(48))') \
       OTP_SECRET_KEY=$(python3 -c 'import secrets;print(secrets.token_urlsafe(24))')
cd backend && .venv/bin/python local_server.py
```

Local mode serves one person, on loopback only. At start the server prints a one-time address
(`http://127.0.0.1:<port>/api/local/session?token=…`). Open it once, and that browser is signed in through an
HttpOnly, SameSite=Strict cookie, so no other program or web page on your computer can use the app. Python 3.12 is
required because the image-text reader has no build for 3.13 or later yet.

</details>

## Privacy: what IBK-openBIM sends

The desktop app checks GitHub Releases for updates about once a day (and every 6 hours while running). It sends
nothing from your plans, projects, estimates or prices.

To adjust optional update settings, go to *Settings → Account & AI*. Updates work the same either way.

## How it's built

| Part | What it is |
| --- | --- |
| `backend/` | FastAPI on Python 3.12: projects as JSON files in a local workspace folder, the takeoff & MEP engines, local readers |
| `frontend/` | React 19 + Vite: the takeoff canvas, 3D IFC viewer, estimates, the Assistant |
| `desktop/` | The Tauri app that bundles both |
| `mcp/` | The MCP server for AI agents, and the shared JavaScript engines |

```bash
cd backend && python -m pytest -q -n auto           # backend tests
(cd frontend && npm run build)                      # frontend build
for f in scripts/test_*.mjs; do node "$f"; done     # node suites
```

Every picture in this README is a capture of the real app on a public bid set; see [`docs/demo/`](docs/demo/).

## Contributing

Pull requests are welcome. Work on a branch and open a PR; the PR template lists the checks. Keep customer data,
vendor price books, real company or person names, and credentials out of the repository. See
[CONTRIBUTING.md](CONTRIBUTING.md) (how to open issues and pull requests), [GOVERNANCE.md](GOVERNANCE.md) (the project's rules), [SUPPORT.md](SUPPORT.md) and the [Code of Conduct](CODE_OF_CONDUCT.md). If you find a security issue, please
report it privately ([SECURITY.md](SECURITY.md)).

<a href="https://github.com/dixonlesley-coder/IBK-openBIM/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=dixonlesley-coder/IBK-openBIM" alt="The people who have contributed to IBK-openBIM">
</a>

## Star history

<a href="https://star-history.com/#dixonlesley-coder/IBK-openBIM&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=dixonlesley-coder/IBK-openBIM&type=Date&theme=dark">
    <img src="https://api.star-history.com/svg?repos=dixonlesley-coder/IBK-openBIM&type=Date" alt="IBK-openBIM's GitHub stars over time" width="100%">
  </picture>
</a>

## License

IBK-openBIM is free software under the [GNU Affero General Public License v3](LICENSE).
Third-party components keep their own licenses: see [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

<div align="center">
<br>
<img src="docs/img/brand/scan-star.svg" alt="" width="48"><br>
<sub>If IBK-openBIM saves you a takeoff, a ⭐ helps others find it.</sub>
</div>
