import assert from "node:assert/strict";
import {
  conditionFinishName,
  conditionDisplayLabel,
  normalizeShapeMeasureRole,
} from "../frontend/src/lib/conditionLabel.js";

let passed = 0;
function test(name, fn) {
  fn();
  passed += 1;
}

// 1. Priority order: name -> description -> product -> buildup(finish) -> buildup(non-labor)
test("uses cond.name first when present", () => {
  const c = {
    finish_tag: "F.08",
    name: "Parket Kayu Jati + Plywood + Rubber",
    description: "Fallback desc",
    product: "Fallback product",
  };
  assert.equal(conditionFinishName(c), "Parket Kayu Jati + Plywood + Rubber");
  assert.equal(conditionDisplayLabel(c), "F.08 · Parket Kayu Jati + Plywood + Rubber");
});

test("falls back to description, then product", () => {
  assert.equal(
    conditionFinishName({ finish_tag: "F.01", description: "Homogeneous Tile 60x60", product: "Roman" }),
    "Homogeneous Tile 60x60",
  );
  assert.equal(
    conditionFinishName({ finish_tag: "F.02", product: "Granit Nero Assoluto" }),
    "Granit Nero Assoluto",
  );
});

// 2. Trailing dash/em-dash/en-dash and whitespace cleanup
test("strips trailing dashes and collapses whitespace", () => {
  assert.equal(
    conditionFinishName({ finish_tag: "W.01", description: "  Cat   Tembok  Interior  -  " }),
    "Cat Tembok Interior",
  );
  assert.equal(
    conditionFinishName({ finish_tag: "W.02", description: "Plaster + Acian —" }),
    "Plaster + Acian",
  );
  assert.equal(
    conditionFinishName({ finish_tag: "W.03", description: "Wallcovering Vinyl –" }),
    "Wallcovering Vinyl",
  );
});

// 3. Duplicate tag / description ("W.16" with description: "W.16") never duplicates
test("returns empty finish name when candidate matches finish_tag case-insensitively", () => {
  const c = { finish_tag: "W.16", description: "w.16" };
  assert.equal(conditionFinishName(c), "");
  assert.equal(conditionDisplayLabel(c), "W.16");
});

test("falls through past duplicate tag in name to real description", () => {
  const c = { finish_tag: "W.16", name: "W.16", description: "Cat Weather Shield" };
  assert.equal(conditionFinishName(c), "Cat Weather Shield");
  assert.equal(conditionDisplayLabel(c), "W.16 · Cat Weather Shield");
});

// 4. Buildup extraction: role === "finish" preferred over other non-labor rows
test("prefers buildup row with role finish (item then spec)", () => {
  const c = {
    finish_tag: "F.09",
    buildup: [
      { role: "substrate", item: "Screed 30mm" },
      { role: "finish", item: "Marmer Carrara 60x60", spec: "Polished" },
      { role: "labor", item: "Tile labor" },
    ],
  };
  assert.equal(conditionFinishName(c), "Marmer Carrara 60x60");
  assert.equal(conditionDisplayLabel(c), "F.09 · Marmer Carrara 60x60");

  const cSpec = {
    finish_tag: "F.10",
    buildup: [
      { role: "finish", item: "", spec: "Epoxy Self-Leveling 2mm" },
    ],
  };
  assert.equal(conditionFinishName(cSpec), "Epoxy Self-Leveling 2mm");
});

// 5. Fallback to first non-labor buildup row; labor-only buildup returns ""
test("falls back to first non-labor buildup row and skips labor-only", () => {
  const cNonLabor = {
    finish_tag: "C.01",
    buildup: [
      { role: "labor", item: "Install labor" },
      { role: "material", item: "Gypsum Board 9mm + Rangka Hollow" },
    ],
  };
  assert.equal(conditionFinishName(cNonLabor), "Gypsum Board 9mm + Rangka Hollow");

  const cLaborOnly = {
    finish_tag: "L.01",
    buildup: [
      { role: "labor", item: "Install labor" },
      { role: "labor", item: "Tile labor" },
    ],
  };
  assert.equal(conditionFinishName(cLaborOnly), "");
  assert.equal(conditionDisplayLabel(cLaborOnly), "L.01");
});

// 6. Skips generic placeholder labels even in top-level fields
test("skips generic labor placeholders in top-level fields", () => {
  assert.equal(
    conditionFinishName({ finish_tag: "W.05", description: "Install labor", product: "Tile labor" }),
    "",
  );
  assert.equal(
    conditionFinishName({
      finish_tag: "W.06",
      description: "Tile labor",
      buildup: [{ role: "finish", item: "Keramik 30x60" }],
    }),
    "Keramik 30x60",
  );
});

// 7. Door / count condition labels like "DR 850mm"
test("handles door condition tags and missing finish_tag cleanly", () => {
  const dr = { finish_tag: "DR 850mm", description: "Pintu Kayu Solid + Kusen" };
  assert.equal(conditionFinishName(dr), "Pintu Kayu Solid + Kusen");
  assert.equal(conditionDisplayLabel(dr), "DR 850mm · Pintu Kayu Solid + Kusen");

  const drTagOnly = { finish_tag: "DR 850mm", name: "DR 850mm" };
  assert.equal(conditionFinishName(drTagOnly), "");
  assert.equal(conditionDisplayLabel(drTagOnly), "DR 850mm");

  const noTag = { description: "Skirting Kayu 100mm" };
  assert.equal(conditionDisplayLabel(noTag), "Skirting Kayu 100mm");

  assert.equal(conditionFinishName(null), "");
  assert.equal(conditionDisplayLabel(undefined), "");
});

// 8. normalizeShapeMeasureRole maps aliases and preserves unknown/non-string values
test("normalizes measure_role aliases case-insensitively and preserves others", () => {
  for (const a of ["area", "AREA", " areas ", "floor", "room", "polygon"]) {
    assert.equal(normalizeShapeMeasureRole(a), "floor_area");
  }
  for (const l of ["length", "LINE", " run "]) {
    assert.equal(normalizeShapeMeasureRole(l), "linear");
  }
  for (const w of ["wall", "wall_area", "Vertical"]) {
    assert.equal(normalizeShapeMeasureRole(w), "surface_area");
  }
  for (const c of ["ea", "EACH", "point"]) {
    assert.equal(normalizeShapeMeasureRole(c), "count");
  }
  for (const d of ["deduction", "opening", "HOLE"]) {
    assert.equal(normalizeShapeMeasureRole(d), "deduct");
  }
  // Canonical and unknown values pass through unchanged
  assert.equal(normalizeShapeMeasureRole("floor_area"), "floor_area");
  assert.equal(normalizeShapeMeasureRole("surface_area"), "surface_area");
  assert.equal(normalizeShapeMeasureRole("custom_role"), "custom_role");
  assert.equal(normalizeShapeMeasureRole(null), null);
  assert.equal(normalizeShapeMeasureRole(undefined), undefined);
  assert.equal(normalizeShapeMeasureRole(42), 42);
});

console.log(`test_condition_label: ${passed} passed`);
