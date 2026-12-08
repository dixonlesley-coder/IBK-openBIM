// 3D Work Plane locking, ray-plane intersection, grid snapping, and visual grid helper.
// Pure Three.js + math (testable in Node with zero DOM imports).
import * as THREE from "three";
import { buildBuildingLevels } from "../../../lib/scene3dMep.js";

export const WORK_PLANE_MODES = [
  { id: "ceiling", label: "Ceiling Datum" },
  { id: "ffl", label: "Floor (FFL)" },
  { id: "fixture", label: "Fixture Height" },
  { id: "custom", label: "Custom Z (m)" },
];

export function resolveWorkPlaneY({
  mode = "ceiling",
  floorIndex = 0,
  customElevationM = 3.2,
  building = null,
  project = null,
} = {}) {
  const b = building || buildBuildingLevels(project || {});
  if (mode === "custom") {
    const z = Number(customElevationM);
    return Number.isFinite(z) ? z : 0;
  }
  if (mode === "ffl") return b.floorElevationM(floorIndex);
  if (mode === "fixture") return b.fixtureElevationM(floorIndex);
  return b.ceilingElevationM(floorIndex);
}

/**
 * Intersect a 3D ray (origin, dir) with horizontal plane y = planeYM.
 * Returns [x, planeYM, z] or null if parallel or behind the ray origin.
 */
export function intersectHorizontalPlane(rayOrigin, rayDir, planeYM) {
  const oy = rayOrigin[1];
  const dy = rayDir[1];
  if (Math.abs(dy) < 1e-7) return null;
  const t = (planeYM - oy) / dy;
  if (t <= 0 || !Number.isFinite(t)) return null;
  return [
    rayOrigin[0] + rayDir[0] * t,
    planeYM,
    rayOrigin[2] + rayDir[2] * t,
  ];
}

export function intersectWorkPlaneRaycaster(raycaster, planeYM) {
  if (!raycaster?.ray) return null;
  const o = raycaster.ray.origin;
  const d = raycaster.ray.direction;
  return intersectHorizontalPlane([o.x, o.y, o.z], [d.x, d.y, d.z], planeYM);
}

export function snapPointToGrid(point, gridStepM = 0.25, enabled = true) {
  if (!point) return null;
  if (!enabled || !(gridStepM > 0)) return [...point];
  return [
    Math.round(point[0] / gridStepM) * gridStepM,
    point[1],
    Math.round(point[2] / gridStepM) * gridStepM,
  ];
}

export function buildWorkPlaneHelper({
  yM = 0,
  bounds = { min: [-10, 0, -10], max: [30, 10, 20] },
  gridStepM = 0.5,
  color = "#0e636b",
} = {}) {
  const group = new THREE.Group();
  group.name = "workPlaneHelper";
  group.userData.excludeFromFit = true;

  const w = Math.max(bounds.max[0] - bounds.min[0], 10);
  const d = Math.max(bounds.max[2] - bounds.min[2], 10);
  const size = Math.ceil(Math.max(w, d) / 2) * 2 + 4;
  const cx = (bounds.min[0] + bounds.max[0]) / 2;
  const cz = (bounds.min[2] + bounds.max[2]) / 2;
  const divisions = Math.max(4, Math.min(200, Math.round(size / Math.max(gridStepM, 0.1))));

  const grid = new THREE.GridHelper(size, divisions, color, "#64748b");
  grid.position.set(cx, yM, cz);
  const mats = Array.isArray(grid.material) ? grid.material : [grid.material];
  for (const m of mats) {
    m.transparent = true;
    m.opacity = 0.35;
    m.depthWrite = false;
  }
  grid.userData.excludeFromFit = true;

  const planeGeo = new THREE.PlaneGeometry(size, size);
  planeGeo.rotateX(-Math.PI / 2);
  const planeMat = new THREE.MeshBasicMaterial({
    color,
    transparent: true,
    opacity: 0.06,
    side: THREE.DoubleSide,
    depthWrite: false,
  });
  const planeMesh = new THREE.Mesh(planeGeo, planeMat);
  planeMesh.position.set(cx, yM, cz);
  planeMesh.userData.excludeFromFit = true;

  group.add(grid, planeMesh);
  return group;
}
