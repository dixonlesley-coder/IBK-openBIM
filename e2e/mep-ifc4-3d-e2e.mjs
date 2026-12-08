// End-to-end browser verification of Milestone 6C:
// Live OpenTakeoff app + Headless Chromium + WebGL 2.0 (SwiftShader) covering:
//   1. Project creation ("Jakarta Office MEP + BIM"), PDF upload + scale calibration,
//      house.mechx.json import, and synthetic 2-storey Architectural .ifc import.
//   2. #mep (MEP Engineering) stage: Building Levels, Mechanical Riser Schematic (View #2),
//      Electrical SLD + Duty Sync (View #3), Design Issues / // VERIFY / 3D Clashes + IssueAck (View #4).
//   3. Takeoff Canvas: 2D MEP Mode (MepCanvasOverlay), Live Pressure Heatmap (View #1),
//      MepInspector ResultCards, Push BOM to Estimate -> 03 Estimate & annotations isystem_mep_v1 buildup rows.
//   4. 3D View -> MEP 3D Authoring & BIM Mode (WebGL <canvas>, color mode switches),
//      IFC4 export (IFCPIPESEGMENT + Pset_iSystem_Hydraulics), PDF calc report (%PDF-),
//      and Bahasa Indonesia (id) UI translation.
// Run: OTP_PYTHON=/opt/pyenv/versions/3.12.16/bin/python3 node e2e/mep-ifc4-3d-e2e.mjs

import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { ROOT, pythonBin, startLocalApp } from "../mcp/test/harness.mjs";

const req = createRequire(import.meta.url);
let playwrightMod;
try {
  playwrightMod = req("playwright");
} catch {
  playwrightMod = await import("../frontend/node_modules/playwright/index.mjs");
}
const { chromium } = playwrightMod;

const CHROME_CANDIDATES = [
  process.env.PLAYWRIGHT_CHROME_PATH,
  process.env.OTP_CHROMIUM_PATH,
  "/usr/bin/google-chrome",
  "/usr/bin/chromium",
  "/usr/bin/chromium-browser",
  "/opt/ms-playwright/chromium-1255/chrome-linux64/chrome",
].filter(Boolean);
const executablePath = CHROME_CANDIDATES.find((p) => existsSync(p));

const tmpDir = mkdtempSync(join(tmpdir(), "otp-mep-e2e-"));
const pdfPath = join(tmpDir, "A101_floor_plan.pdf");
const ifcPath = join(tmpDir, "arch_2storey.ifc");

// Generate synthetic 1-page PDF floor plan (842 x 595 pt = 1684 x 1190 px at 2 px/pt)
// and synthetic 2-storey Architectural IFC4 (L1=0.0m, L2=+3.5m) with an overhead beam
// positioned to intersect house.mechx.json pipe e_cw_A0_B0 (sheet x=10..13m, y=7m, z=3.2m).
execFileSync(
  pythonBin(),
  [
    "-c",
    `
import sys
import numpy as np
import ifcopenshell
import ifcopenshell.api
from reportlab.pdfgen import canvas as rl_canvas

pdf_out, ifc_out = sys.argv[1], sys.argv[2]

# 1. Synthetic 1-page PDF floor plan
c = rl_canvas.Canvas(pdf_out, pagesize=(842.0, 595.0))
c.setTitle("Jakarta Office MEP + BIM - A101")
c.rect(40, 40, 762, 515)
c.rect(80, 120, 320, 260)
c.rect(400, 120, 320, 260)
c.setFont("Helvetica-Bold", 12)
c.drawString(56, 530, "Jakarta Office MEP + BIM - Sheet A101 (Lantai 1) 1:50")
c.setFont("Helvetica", 9)
c.drawString(180, 250, "Office 101")
c.drawString(520, 250, "WC / Utility 102")
c.save()

# 2. Synthetic 2-storey Architectural IFC4 (millimeters)
f = ifcopenshell.api.run("project.create_file", version="IFC4")
proj = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcProject", name="Jakarta Office Arch")
ifcopenshell.api.run("unit.assign_unit", f, length={"is_metric": True, "raw": "MILLIMETERS"})
ctx = ifcopenshell.api.run("context.add_context", f, context_type="Model")
body = ifcopenshell.api.run("context.add_context", f, context_type="Model", context_identifier="Body", target_view="MODEL_VIEW", parent=ctx)

site = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcSite", name="Jakarta Site")
bldg = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuilding", name="Jakarta Office")
st_l1 = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuildingStorey", name="Lantai 1")
st_l1.Elevation = 0.0
st_l2 = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuildingStorey", name="Lantai 2")
st_l2.Elevation = 3500.0

ifcopenshell.api.run("aggregate.assign_object", f, relating_object=proj, products=[site])
ifcopenshell.api.run("aggregate.assign_object", f, relating_object=site, products=[bldg])
ifcopenshell.api.run("aggregate.assign_object", f, relating_object=bldg, products=[st_l1, st_l2])

def add_box(cls_name, name, storey, x_mm, y_mm, z_mm, dx, dy, dz):
    ent = ifcopenshell.api.run("root.create_entity", f, ifc_class=cls_name, name=name)
    ifcopenshell.api.run("spatial.assign_container", f, relating_structure=storey, products=[ent])
    p2d = f.createIfcAxis2Placement2D(f.createIfcCartesianPoint((dx * 0.5, dy * 0.5)))
    prof = f.createIfcRectangleProfileDef("AREA", None, p2d, dx, dy)
    pos3d = f.createIfcAxis2Placement3D(f.createIfcCartesianPoint((0.0, 0.0, 0.0)))
    solid = f.createIfcExtrudedAreaSolid(prof, pos3d, f.createIfcDirection((0.0, 0.0, 1.0)), dz)
    rep = f.createIfcShapeRepresentation(body, "Body", "SweptSolid", [solid])
    ifcopenshell.api.run("geometry.assign_representation", f, product=ent, representation=rep)
    mat = np.eye(4, dtype=float)
    mat[0, 3], mat[1, 3], mat[2, 3] = x_mm, y_mm, z_mm
    ifcopenshell.api.run("geometry.edit_object_placement", f, product=ent, matrix=mat, is_si=False)
    return ent

# Footprint 24m x 20m -> with 2m margin, sheet_x = ifc_x + 2m, sheet_y = 22m - ifc_y
add_box("IfcSlab", "Slab L1", st_l1, 0.0, 0.0, -200.0, 24000.0, 20000.0, 200.0)
add_box("IfcSlab", "Slab L2", st_l2, 0.0, 0.0, 3300.0, 24000.0, 20000.0, 200.0)
add_box("IfcWall", "South Wall L1", st_l1, 0.0, 0.0, 0.0, 24000.0, 200.0, 3500.0)
add_box("IfcWall", "West Wall L1", st_l1, 0.0, 0.0, 0.0, 200.0, 20000.0, 3500.0)
add_box("IfcColumn", "Col C1", st_l1, 11800.0, 9800.0, 0.0, 400.0, 400.0, 3500.0)
# Beam intersecting house.mechx pipe e_cw_A0_B0 (sheet x=10..13m, y=7m -> ifc_x=8..11m, ifc_y=15m)
add_box("IfcBeam", "Beam B1", st_l1, 9300.0, 12000.0, 3050.0, 400.0, 6000.0, 400.0)

for storey, sname, lx, ly, dx, dy, dz in (
    (st_l1, "Office 101", 500.0, 500.0, 11000.0, 9000.0, 3000.0),
    (st_l1, "WC 102", 12000.0, 500.0, 6000.0, 5000.0, 2800.0),
    (st_l2, "Office 201", 500.0, 500.0, 11000.0, 9000.0, 3000.0),
):
    sp = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcSpace", name=sname)
    sp.LongName = sname
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=storey, products=[sp])
    p2d = f.createIfcAxis2Placement2D(f.createIfcCartesianPoint((dx * 0.5, dy * 0.5)))
    prof = f.createIfcRectangleProfileDef("AREA", None, p2d, dx, dy)
    pos3d = f.createIfcAxis2Placement3D(f.createIfcCartesianPoint((0.0, 0.0, 0.0)))
    solid = f.createIfcExtrudedAreaSolid(prof, pos3d, f.createIfcDirection((0.0, 0.0, 1.0)), dz)
    rep = f.createIfcShapeRepresentation(body, "Body", "SweptSolid", [solid])
    ifcopenshell.api.run("geometry.assign_representation", f, product=sp, representation=rep)
    mat = np.eye(4, dtype=float)
    mat[0, 3], mat[1, 3], mat[2, 3] = lx, ly, (0.0 if storey == st_l1 else 3500.0)
    ifcopenshell.api.run("geometry.edit_object_placement", f, product=sp, matrix=mat, is_si=False)

grid = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcGrid", name="Main Grid")
ifcopenshell.api.run("spatial.assign_container", f, relating_structure=st_l1, products=[grid])
u_axes = []
for tag, x in (("1", 0.0), ("2", 12000.0), ("3", 24000.0)):
    pl = f.createIfcPolyline([f.createIfcCartesianPoint((x, 0.0)), f.createIfcCartesianPoint((x, 20000.0))])
    u_axes.append(f.createIfcGridAxis(tag, pl, True))
v_axes = []
for tag, y in (("A", 0.0), ("B", 10000.0), ("C", 20000.0)):
    pl = f.createIfcPolyline([f.createIfcCartesianPoint((0.0, y)), f.createIfcCartesianPoint((24000.0, y))])
    v_axes.append(f.createIfcGridAxis(tag, pl, True))
grid.UAxes = u_axes
grid.VAxes = v_axes

f.write(ifc_out)
`,
    pdfPath,
    ifcPath,
  ],
  { cwd: join(ROOT, "backend"), stdio: "pipe" },
);

const app = await startLocalApp();
let browser;
const pageErrors = [];

try {
  // ── 1. Create project, upload synthetic PDF + calibrate scale, import house.mechx.json + Arch IFC ──
  const proj = await app.person("POST", "/api/projects", { name: "Jakarta Office MEP + BIM" });
  const pid = proj.id;
  assert.ok(pid, "project created");

  // Upload PDF floor plan
  const pdfForm = new FormData();
  pdfForm.append("files", new Blob([readFileSync(pdfPath)], { type: "application/pdf" }), "A101_floor_plan.pdf");
  pdfForm.append("document_type", "drawing");
  const upRes = await fetch(`${app.url}/api/projects/${pid}/upload`, {
    method: "POST",
    headers: { "X-OTP-Local-Token": app.localToken },
    body: pdfForm,
  });
  assert.equal(upRes.status, 200, `PDF upload failed: ${await upRes.clone().text()}`);

  // Calibrate PDF floor plan to 0.02 m/px (1:50 at 2 px/pt -> units_per_px = 0.02 / 0.3048 ft/px)
  const ann0 = await app.person("GET", `/api/projects/${pid}/canvas/annotations`);
  const upp = 0.02 / 0.3048;
  await app.person("PUT", `/api/projects/${pid}/canvas/annotations`, {
    ...ann0,
    base_rev: ann0.rev || 0,
    units: "metric",
    sheet_tabs: ["A101_floor_plan.pdf"],
    sheets: [
      {
        sheet_id: "A101_floor_plan.pdf",
        units_per_px: upp,
        scale_label: "1:50",
        scale_origin: { actor: "e2e", confirmed: true, ts: new Date().toISOString() },
      },
    ],
  });

  // Import house.mechx.json
  const houseMechx = JSON.parse(
    readFileSync(join(ROOT, "backend/tests/fixtures/isystem_oracles/house.mechx.json"), "utf8"),
  );
  const impMechx = await app.person("POST", `/api/projects/${pid}/mep/import-mechx`, {
    mechx: houseMechx,
    solve: true,
  });
  assert.ok(impMechx.decoded?.nodes > 0, "house.mechx.json nodes imported");
  assert.ok(impMechx.solve?.water, "house.mechx.json solved on import");

  // Import synthetic 2-storey Architectural .ifc
  const ifcForm = new FormData();
  ifcForm.append("file", new Blob([readFileSync(ifcPath)], { type: "application/octet-stream" }), "arch_2storey.ifc");
  const impArchRes = await fetch(`${app.url}/api/projects/${pid}/mep/ifc/import-arch`, {
    method: "POST",
    headers: { "X-OTP-Local-Token": app.localToken },
    body: ifcForm,
  });
  assert.equal(impArchRes.status, 200, `Arch IFC import failed: ${await impArchRes.clone().text()}`);
  const impArch = await impArchRes.json();
  assert.equal(impArch.storeys?.length, 2, "2 architectural storeys imported");
  assert.deepEqual(impArch.glbs_generated, [0, 1], "storey 0 & 1 GLBs generated");
  assert.ok(impArch.obstacles_count >= 5, "structural obstacles extracted");

  // Map house L1 nodes onto uploaded A101_floor_plan.pdf so 2D MEP Canvas + Pressure Heatmap render on it,
  // while keeping L2 nodes on floor 1 so 2-storey Riser Schematic, Electrical SLD & 3D BIM all work together.
  const curMep = await app.person("GET", `/api/projects/${pid}/mep`);
  const remappedNodes = (curMep.model.network?.nodes || []).map((n) =>
    n.sheetId === "s_L1" ? { ...n, sheetId: "A101_floor_plan.pdf" } : n,
  );
  const updatedCal = { ...(curMep.model.project?.calibrations || {}), "A101_floor_plan.pdf": 0.02 };
  const updatedSf = { ...(curMep.model.sheetFloors || {}), "A101_floor_plan.pdf": 0 };
  await app.person("PUT", `/api/projects/${pid}/mep`, {
    expected_rev: curMep.rev,
    project_name: "Jakarta Office MEP + BIM",
    building: {
      floors: curMep.model.project.floors,
      ground_index: curMep.model.project.ground_index ?? 0,
      calibrations: updatedCal,
      sheet_floors: updatedSf,
    },
    network: {
      nodes: remappedNodes,
      edges: curMep.model.network.edges,
    },
  });

  // ── 2. Launch headless Chromium with SwiftShader WebGL 2.0 ──
  browser = await chromium.launch({
    headless: true,
    ...(executablePath ? { executablePath } : {}),
    args: [
      "--no-sandbox",
      "--use-gl=angle",
      "--use-angle=swiftshader",
      "--enable-webgl",
      "--ignore-gpu-blocklist",
    ],
  });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  page.on("pageerror", (err) => {
    pageErrors.push(`pageerror: ${err?.stack || err?.message || String(err)}`);
  });

  // Sign browser into local session and navigate to #mep
  await page.goto(
    `${app.url}/api/local/session?token=${encodeURIComponent(app.localToken)}&next=${encodeURIComponent(`/projects/${pid}#mep`)}`,
  );
  // Dismiss first-run modal if shown
  await page.getByTestId("first-run-skip").click({ timeout: 12_000 }).catch(() => {});
  await page.getByTestId("first-run").waitFor({ state: "detached", timeout: 5000 }).catch(() => {});

  // Verify #mep stage loaded
  await page.getByRole("tablist", { name: "MEP Engineering views" }).waitFor({ timeout: 20_000 });

  // Building Setup Tab: floor levels render with ground-relative elevations
  await page.getByText("Building Levels (Ground-Relative Datum)").waitFor();
  await page.locator(".mep-floor-row").first().waitFor();
  const floorRowsCount = await page.locator(".mep-floor-row").count();
  assert.equal(floorRowsCount, 2, "BuildingLevels displays 2 storeys");
  await page.getByText("FFL +0.00 m").waitFor();
  await page.getByText("FFL +3.50 m").waitFor();
  await page.locator(".mep-table tbody tr").first().waitFor();
  await page.getByText("0.020000").first().waitFor();

  // Mechanical Riser Tab (View #2)
  await page.getByRole("tab", { name: "Riser Schematic" }).click();
  await page.getByRole("button", { name: "Clean Water", exact: true }).waitFor();
  await page.getByRole("button", { name: "Waste & Vent", exact: true }).waitFor();
  const riserSvg = page.locator(".mep-svg-viewport svg").first();
  await riserSvg.waitFor();
  assert.ok((await riserSvg.locator("line").count()) >= 4, "Riser SVG renders floor lines and risers");
  assert.ok((await riserSvg.locator("circle").count()) >= 2, "Riser SVG renders node circles");
  await page.getByRole("button", { name: "Clean Water", exact: true }).click();
  await page.waitForFunction(() => document.querySelectorAll(".mep-svg-viewport svg line").length >= 2);

  // Electrical SLD Tab (View #3)
  await page.getByRole("tab", { name: "Electrical SLD" }).click();
  const sldSvg = page.locator(".mep-svg-viewport svg").first();
  await sldSvg.waitFor();
  assert.ok((await sldSvg.locator("rect").count()) >= 1, "Electrical SLD SVG renders utility/panel rects");
  await page.getByText("Panel Schedule: Panel Rumah").waitFor();
  await page.getByRole("button", { name: "Sync MEP Equipment Duties" }).click();
  await page.locator(".mep-badge-ok", { hasText: /MEP equipment duties|MEP duties already up to date/i }).waitFor({ timeout: 15_000 });

  // Design Issues & // VERIFY Tab (View #4)
  await page.getByRole("tab", { name: /Design Issues/ }).click();
  await page.getByRole("button", { name: "Run 3D Clash Check" }).waitFor();
  await page.locator(".mep-badge-danger", { hasText: "// VERIFY" }).first().waitFor();
  await page.getByText("downfeed-below-target").first().waitFor();

  // Run 3D Clash Check and verify clash renders
  await page.getByRole("button", { name: "Run 3D Clash Check" }).click();
  await page.locator(".mep-badge-danger", { hasText: "3D Clash" }).first().waitFor({ timeout: 15_000 });

  // Switch back to All issues and acknowledge an issue (IssueAck)
  await page.getByRole("button", { name: /^All \(/ }).click();
  await page.getByRole("button", { name: "Acknowledge" }).first().click();
  await page.getByPlaceholder("Reviewer name").fill("Ir. Budi");
  await page.getByPlaceholder("Audit note / engineering justification").fill("Verified pump pressure margin");
  await page.getByRole("button", { name: "Save Ack" }).click();
  await page.locator(".mep-badge-ok", { hasText: /Acked · Ir\. Budi/ }).first().waitFor({ timeout: 10_000 });

  // ── 3. Open Takeoff Canvas, 2D MEP Mode, Heatmap, Inspector, Push BOM -> 03 Estimate ──
  await page.goto(`${app.url}/projects/${pid}/canvas?sheet=${encodeURIComponent("A101_floor_plan.pdf")}`);
  await page.locator('button[name="mep-mode"]').waitFor({ timeout: 20_000 });

  // Toggle 2D MEP Mode on if not already active
  const mepBtn = page.locator('button[name="mep-mode"]');
  if ((await mepBtn.getAttribute("aria-pressed")) !== "true") {
    await mepBtn.click();
  }
  await page.waitForFunction(() => document.querySelector('button[name="mep-mode"]')?.getAttribute("aria-pressed") === "true");

  // Verify MepCanvasOverlay SVG pipes & nodes on A101_floor_plan.pdf
  const overlay = page.locator('g[data-mep-overlay="A101_floor_plan.pdf"]');
  await overlay.waitFor({ timeout: 15_000 });
  assert.ok((await overlay.locator("line").count()) >= 5, "MepCanvasOverlay renders SVG pipes");
  assert.ok((await overlay.locator("circle").count()) >= 3, "MepCanvasOverlay renders SVG nodes");

  // Toggle Live Pressure Heatmap (View #1) on
  const hmCheckbox = page.locator('aside[aria-label="MEP Inspector"] label', { hasText: "Live pressure heatmap overlay" }).locator('input[type="checkbox"]');
  await hmCheckbox.check();
  const heatmapG = page.locator('g[data-mep-heatmap="true"]');
  await heatmapG.waitFor({ timeout: 15_000 });
  assert.ok((await heatmapG.locator("image").count()) === 1, "Pressure heatmap image renders");
  await page.getByRole("status", { name: "Pressure heatmap legend" }).waitFor();

  // Verify MepInspector ResultCards
  const resultCards = page.locator('aside[aria-label="MEP Inspector"] .mep-result-card');
  assert.ok((await resultCards.count()) >= 3, "MepInspector ResultCards render");

  // Push BOM to Estimate
  await page.getByRole("button", { name: "Push BOM to Estimate" }).click();
  const pushDialog = page.getByRole("dialog", { name: "Push MEP BOM to Estimate" });
  await pushDialog.waitFor({ timeout: 15_000 });
  await pushDialog.getByRole("button", { name: /Confirm & Push \d+ rows/ }).click();
  await pushDialog.getByText("BOM pushed to Estimate").waitFor({ timeout: 15_000 });
  await pushDialog.getByRole("button", { name: "Done" }).click();
  await pushDialog.waitFor({ state: "detached" });

  // Verify pending isystem_mep_v1 buildup rows exist in annotations
  const annAfterPush = await app.person("GET", `/api/projects/${pid}/canvas/annotations`);
  const mepConds = (annAfterPush.conditions || []).filter((c) =>
    (c.buildup || []).some((r) => r?.source?.method === "isystem_mep_v1" && r?.origin?.reviewed === false),
  );
  assert.ok(mepConds.length >= 2, `Expected >=2 MEP conditions with pending isystem_mep_v1 buildup rows, got ${mepConds.length}`);

  // Navigate to 03 Estimate stage in browser and verify it loads cleanly
  await page.goto(`${app.url}/projects/${pid}#estimate`);
  await page.locator('[data-tab-panel="estimate"]').waitFor({ timeout: 15_000 });

  // ── 4. Open 3D View -> MEP 3D Authoring & BIM Mode (WebGL), IFC4 export, PDF calc report ──
  await page.goto(`${app.url}/projects/${pid}/canvas?mep=1&sheet=${encodeURIComponent("A101_floor_plan.pdf")}`);
  await page.locator('button[name="view-3d"]').waitFor({ timeout: 20_000 });
  // Wait for PDF sheet + MEP overlay to finish rendering before pressing 3D
  await page.locator('g[data-mep-overlay="A101_floor_plan.pdf"]').waitFor({ timeout: 15_000 });
  await page.waitForFunction(() => document.querySelectorAll("canvas").length >= 1);
  await page.locator('button[name="view-3d"]').click();
  await page.locator('[data-view3d-mode-toggle="1"] button', { hasText: "MEP 3D Authoring & BIM" }).waitFor({ timeout: 15_000 });

  // If View3D opened in Takeoff 3D first, switch to MEP 3D Authoring & BIM
  const mep3dToggle = page.locator('[data-view3d-mode-toggle="1"] button', { hasText: "MEP 3D Authoring & BIM" });
  if ((await page.locator('[data-mep-view3d="1"]').count()) === 0) {
    await mep3dToggle.click();
  }
  const mep3dView = page.locator('[data-mep-view3d="1"]');
  await mep3dView.waitFor({ timeout: 20_000 });

  // Verify WebGL <canvas> renders cleanly inside Mep3DAuthoringView
  const canvasEl = mep3dView.locator("canvas").first();
  await canvasEl.waitFor({ timeout: 15_000 });
  const webglCheck = await page.evaluate(() => {
    const cv = document.querySelector('[data-mep-view3d="1"] canvas');
    if (!cv) return { ok: false, reason: "no canvas" };
    const gl = cv.getContext("webgl2") || cv.getContext("webgl");
    return {
      ok: Boolean(gl && cv.width > 0 && cv.height > 0),
      width: cv.width,
      height: cv.height,
      version: gl ? gl.getParameter(gl.VERSION) : null,
      renderer: gl ? gl.getParameter(gl.RENDERER) : null,
    };
  });
  assert.ok(webglCheck.ok, `WebGL <canvas> check failed: ${JSON.stringify(webglCheck)}`);

  // Switch color modes (pressure, issues)
  await mep3dView.getByRole("button", { name: "Pressure", exact: true }).click();
  await mep3dView.getByText("Legend · pressure").waitFor();
  await mep3dView.getByRole("button", { name: "Issues & Clashes", exact: true }).click();
  await mep3dView.getByText("Legend · issues").waitFor();

  // Verify IFC4 export endpoint returns valid ISO-10303-21 IFC4 with IFCPIPESEGMENT & Pset_iSystem_Hydraulics
  const ifcExportRes = await fetch(`${app.url}/api/projects/${pid}/mep/ifc/export`, {
    headers: { "X-OTP-Local-Token": app.localToken },
  });
  assert.equal(ifcExportRes.status, 200, "IFC4 export status 200");
  const ifcText = await ifcExportRes.text();
  assert.ok(ifcText.startsWith("ISO-10303-21;"), "IFC4 starts with ISO-10303-21;");
  assert.ok(ifcText.includes("IFC4"), "IFC4 schema present");
  assert.ok(ifcText.includes("IFCPIPESEGMENT"), "IFCPIPESEGMENT present");
  assert.ok(ifcText.includes("Pset_iSystem_Hydraulics"), "Pset_iSystem_Hydraulics present");

  // Verify PDF calculation report endpoint returns %PDF-
  const pdfReportRes = await fetch(`${app.url}/api/projects/${pid}/mep/export/calc-report?format=pdf&lang=bilingual`, {
    headers: { "X-OTP-Local-Token": app.localToken },
  });
  assert.equal(pdfReportRes.status, 200, "PDF calc report status 200");
  const pdfBuf = Buffer.from(await pdfReportRes.arrayBuffer());
  assert.equal(pdfBuf.subarray(0, 5).toString("ascii"), "%PDF-", "Calc report starts with %PDF-");

  // ── 5. Switch app language to Bahasa Indonesia (id) and verify Indonesian UI copy ──
  await page.goto(`${app.url}/settings#account`);
  await page.locator("#ot-language").waitFor({ timeout: 15_000 });
  await page.locator("#ot-language").selectOption("id");
  await page.waitForFunction(() => localStorage.getItem("ot-language") === "id");
  await page.goto(`${app.url}/projects/${pid}#mep`);
  await page.getByText("Gedung & Standar").first().waitFor({ timeout: 15_000 });
  await page.getByText("Level Gedung (Datum Relatif Tanah)").waitFor();
  await page.getByText("Skema Riser").waitFor();
  await page.getByText("Buka Kanvas 2D MEP").waitFor();

  assert.deepEqual(pageErrors, [], `Uncaught browser page errors: ${pageErrors.join(" | ")}`);
  console.log(
    `mep-ifc4-3d-e2e: ok (WebGL ${webglCheck.width}x${webglCheck.height} ${webglCheck.version || "webgl"}, ${mepConds.length} CSI MEP conditions pushed, IFC4 ${ifcText.length} bytes, PDF ${pdfBuf.length} bytes, id locale verified, 0 pageerrors)`,
  );
} finally {
  await browser?.close();
  await app.stop();
  rmSync(tmpDir, { recursive: true, force: true });
}
