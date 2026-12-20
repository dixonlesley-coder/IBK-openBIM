// Node tests for conditionPickerMeta (lib/suggestions.js)
// Run: node scripts/test_finish_picker.mjs
import assert from "node:assert/strict";
import { conditionPickerMeta } from "../frontend/src/lib/suggestions.js";

const conditions = [
  { id: "r1", finish_tag: "ROOF - LOW-SLOPE FIELD", trade: "roofing", measure_kind: "area", buildup: [] },
  { id: "r2", finish_tag: "ROOF - PANEL ROOF AREA", trade: "roofing", measure_kind: "area", buildup: [] },
  { id: "d1", finish_tag: "DR 850mm", trade: "doors", measure_kind: "count", buildup: [] },
  { id: "d2", finish_tag: "DR 600mm", trade: "doors", measure_kind: "count", buildup: [] },
  { id: "w1", finish_tag: "WINDOW - NO MARK", trade: "doors_windows", measure_kind: "count", buildup: [] },
  {
    id: "f05", finish_tag: "F.05", flooring_type: "stone",
    buildup: [
      { role: "labor", item: "Tile labor", basis: "area_sf" },
      { role: "finish", item: "Rumput Sintetis + Drainage Cell -", basis: "area_sf" },
    ],
  },
  {
    id: "f06", finish_tag: "F.06", flooring_type: "unknown",
    buildup: [
      { role: "labor", item: "Install labor", basis: "area_sf" },
      { role: "finish", item: "Carolo Gris 60x60cm ex. HABITAT", basis: "area_sf" },
    ],
  },
  {
    id: "f03", finish_tag: "F.03", flooring_type: "unknown",
    buildup: [
      { role: "finish", item: "Moscow Gray 60x60cm ex. HABITAT", basis: "area_sf" },
    ],
  },
  {
    id: "f10", finish_tag: "F.10", flooring_type: "unknown",
    buildup: [
      { role: "finish", item: "Keramik 60x60cm Anti Slip", basis: "area_sf" },
    ],
  },
  {
    id: "ft", finish_tag: "FLOOR TRANSITION", flooring_type: "transition",
    buildup: [
      { role: "transition", item: "FLOOR TRANSITION", basis: "perimeter_lf" },
    ],
  },
  {
    id: "uf", finish_tag: "UNASSIGNED FLOOR", flooring_type: "unknown",
    buildup: [],
  },
];

// 1. Selecting a flooring area (F.06) shows ONLY flooring finishes F.03, F.05, F.10 sorted naturally
{
  const meta = conditionPickerMeta([{ id: "s1", condition_id: "f06", measure_role: "floor_area" }], conditions, "f06");
  assert.equal(meta.isFinish, true);
  assert.equal(meta.placeholder, "Select finish…");
  assert.deepEqual(meta.options.map((o) => o.finish_tag), ["F.03", "F.05", "F.10"]);
  assert.equal(meta.options[0].label, "F.03 — Moscow Gray 60x60cm ex. HABITAT");
  assert.equal(meta.options[1].label, "F.05 — Rumput Sintetis + Drainage Cell");
  assert.equal(meta.options[2].label, "F.10 — Keramik 60x60cm Anti Slip");
}

// 2. Selecting a door count shows only other door counts (not windows or flooring)
{
  const meta = conditionPickerMeta([{ id: "s2", condition_id: "d1", measure_role: "count" }], conditions, "d1");
  assert.equal(meta.isFinish, false);
  assert.equal(meta.placeholder, "Change condition…");
  assert.deepEqual(meta.options.map((o) => o.finish_tag), ["DR 600mm"]);
}

// 3. Selecting a roofing area shows only other roofing areas (not flooring F.*)
{
  const meta = conditionPickerMeta([{ id: "s3", condition_id: "r1", measure_role: "floor_area" }], conditions, "r1");
  assert.deepEqual(meta.options.map((o) => o.finish_tag), ["ROOF - PANEL ROOF AREA"]);
}

console.log("all finish picker checks passed");
