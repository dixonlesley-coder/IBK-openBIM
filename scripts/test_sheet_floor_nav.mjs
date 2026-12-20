// Node tests for lib/sheetFloorNav.js (Option B floor & discipline grouping)
// Run: node scripts/test_sheet_floor_nav.mjs
import assert from "node:assert/strict";
import { buildFloorNavModel, classifyDiscipline, classifyFloor } from "../frontend/src/lib/sheetFloorNav.js";

const entries = [
  { key: "ar#1", number: "", title: "GAMBAR KERJA ARSITEKTUR", full: "GAMBAR KERJA ARSITEKTUR" },
  { key: "ar#3", number: "A1-001", title: "SITE PLAN 1", full: "A1-001 SITE PLAN 1" },
  { key: "ar#6", number: "A2-001", title: "DENAH LANTAI LOWER GROUND (LG)", full: "A2-001 DENAH LANTAI LOWER GROUND (LG)" },
  { key: "ar#7", number: "A2-002", title: "DENAH LANTAI 1", full: "A2-002 DENAH LANTAI 1" },
  { key: "ar#8", number: "A2-003", title: "DENAH LANTAI 2", full: "A2-003 DENAH LANTAI 2" },
  { key: "ar#9", number: "A2-004", title: "DENAH LANTAI MEZZANINE", full: "A2-004 DENAH LANTAI MEZZANINE" },
  { key: "ar#10", number: "A2-005", title: "DENAH LANTAI MEP ROOM", full: "A2-005 DENAH LANTAI MEP ROOM" },
  { key: "ar#11", number: "A2-006", title: "DENAH ATAP", full: "A2-006 DENAH ATAP" },
  { key: "ar#20", number: "A3-001", title: "TAMPAK A & B", full: "A3-001 TAMPAK A & B" },
  { key: "ar#33", number: "A5-001A", title: "NOTASI FINISHING LANTAI", full: "A5-001A NOTASI FINISHING LANTAI" },
  { key: "ar#35", number: "A5-001", title: "DENAH FINISHING LANTAI, LANTAI LG", full: "A5-001 DENAH FINISHING LANTAI, LANTAI LG" },
  { key: "ar#36", number: "A5-002", title: "DENAH FINISHING LANTAI, LANTAI 1", full: "A5-002 DENAH FINISHING LANTAI, LANTAI 1" },
  { key: "ar#47", number: "A6-006", title: "DENAH FINISHING DINDING, LT-ATAP", full: "A6-006 DENAH FINISHING DINDING, LT-ATAP" },
  { key: "ar#48", number: "", title: "Denah Penempatan Kusen Lantai Lg", full: "Denah Penempatan Kusen Lantai Lg" },
  { key: "ar#53", number: "", title: "Tampak Depan Kusen Pintu", full: "Tampak Depan Kusen Pintu" },
  { key: "str#3", number: "STR-01-01", title: "STANDART DETAIL 1", full: "STR-01-01 STANDART DETAIL 1" },
  { key: "str#10", number: "STR-01-07", title: "DENAH BALOK & PELAT LANTAI 1", full: "STR-01-07 DENAH BALOK & PELAT LANTAI 1", level: "Ground Floor" },
];

const shapes = [
  { id: "s1", sheet_id: "ar#36", origin: { reviewed: false } },
  { id: "s2", sheet_id: "ar#36", origin: { reviewed: false } },
  { id: "s3", sheet_id: "ar#7", origin: { reviewed: true } },
];

const model = buildFloorNavModel({
  sheetEntries: entries,
  indexedByKey: {},
  shapes,
  activeKey: "ar#36",
});

assert.deepEqual(
  model.floors.map((f) => f.code),
  ["RF", "MEP", "MZ", "L2", "L1", "LG", "GEN"],
  "floors must be ordered top-to-bottom with GEN last",
);
assert.equal(model.activeFloorId, "L1");
assert.deepEqual(model.disciplines.map((d) => d.code), ["AR", "STR"]);

const l1 = model.floors.find((f) => f.code === "L1");
assert.deepEqual(l1.sheets.map((s) => s.number), ["A2-002", "A5-002", "STR-01-07"]);
assert.equal(l1.suggestedCount, 2);
assert.equal(l1.keptCount, 1);

const gen = model.floors.find((f) => f.code === "GEN");
assert.equal(gen.sheets.find((s) => s.key === "ar#33").genGroup, "schedules");
assert.equal(gen.sheets.find((s) => s.key === "ar#20").genGroup, "elev_sec");
assert.equal(gen.sheets.find((s) => s.key === "ar#3").genGroup, "site");
assert.equal(gen.sheets.find((s) => s.key === "str#3").genGroup, "details");
assert.equal(gen.sheets.find((s) => s.key === "ar#53").genGroup, "schedules");

const lg = model.floors.find((f) => f.code === "LG");
assert.ok(lg.sheets.some((s) => s.key === "ar#48"), "Denah Penempatan Kusen Lantai Lg belongs on LG");

assert.equal(classifyDiscipline(entries.find((e) => e.key === "str#10")), "struct");
assert.equal(classifyFloor(entries.find((e) => e.key === "str#10")).code, "L1", "title LANTAI 1 overrides generic Ground Floor level");

console.log("all sheet floor nav checks passed");
