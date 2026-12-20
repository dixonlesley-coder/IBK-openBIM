// Interactive 6-plane THREE.Plane 3D Section Box slicer & per-storey visibility filter.
import * as THREE from "three";

export function createSectionBox(bounds = null) {
  const b = bounds || { min: [-5, -1, -5], max: [25, 12, 20] };
  return {
    enabled: false,
    min: [...b.min],
    max: [...b.max],
    bounds: { min: [...b.min], max: [...b.max] },
  };
}

export function resetSectionBoxBounds(box, bounds) {
  const b = bounds || box.bounds;
  return {
    ...box,
    min: [...b.min],
    max: [...b.max],
    bounds: { min: [...b.min], max: [...b.max] },
  };
}

export function updateSectionBoxFace(box, axis, side, valueM) {
  const val = Number(valueM);
  if (!Number.isFinite(val) || axis < 0 || axis > 2) return box;
  const min = [...box.min];
  const max = [...box.max];
  const minGap = 0.25;
  if (side === "min") {
    min[axis] = Math.min(val, max[axis] - minGap);
  } else {
    max[axis] = Math.max(val, min[axis] + minGap);
  }
  return { ...box, min, max };
}

/**
 * Converts a section box to 6 THREE.Plane clipping planes.
 * Three.js keeps points where plane.distanceToPoint(p) >= 0 (normal.dot(p) + constant >= 0).
 */
export function sectionBoxToThreePlanes(box) {
  if (!box?.enabled) return [];
  const [x0, y0, z0] = box.min;
  const [x1, y1, z1] = box.max;
  return [
    new THREE.Plane(new THREE.Vector3(1, 0, 0), -x0),
    new THREE.Plane(new THREE.Vector3(-1, 0, 0), x1),
    new THREE.Plane(new THREE.Vector3(0, 1, 0), -y0),
    new THREE.Plane(new THREE.Vector3(0, -1, 0), y1),
    new THREE.Plane(new THREE.Vector3(0, 0, 1), -z0),
    new THREE.Plane(new THREE.Vector3(0, 0, -1), z1),
  ];
}

export function isPointInsideSectionBox(box, pt) {
  if (!box?.enabled) return true;
  return (
    pt[0] >= box.min[0] && pt[0] <= box.max[0] &&
    pt[1] >= box.min[1] && pt[1] <= box.max[1] &&
    pt[2] >= box.min[2] && pt[2] <= box.max[2]
  );
}

export function applySectionBoxToScene(renderer, roots, box) {
  const planes = sectionBoxToThreePlanes(box);
  const hasClipping = planes.length > 0;
  if (renderer) renderer.localClippingEnabled = hasClipping;
  for (const root of roots || []) {
    if (!root) continue;
    root.traverse((o) => {
      if (o.userData?.isSectionBoxHelper) return;
      const mats = Array.isArray(o.material) ? o.material : o.material ? [o.material] : [];
      for (const m of mats) {
        if (!m) continue;
        const hadClipping = Array.isArray(m.clippingPlanes) && m.clippingPlanes.length > 0;
        if (!hadClipping && !hasClipping) continue;
        m.clippingPlanes = hasClipping ? planes : null;
        m.clipShadows = hasClipping;
        if (hadClipping !== hasClipping) {
          m.needsUpdate = true;
        }
      }
    });
  }
  return planes;
}

export function buildSectionBoxHelper(box) {
  if (!box?.enabled) return null;
  const w = Math.max(box.max[0] - box.min[0], 0.05);
  const h = Math.max(box.max[1] - box.min[1], 0.05);
  const d = Math.max(box.max[2] - box.min[2], 0.05);
  const cx = (box.min[0] + box.max[0]) / 2;
  const cy = (box.min[1] + box.max[1]) / 2;
  const cz = (box.min[2] + box.max[2]) / 2;
  const geo = new THREE.EdgesGeometry(new THREE.BoxGeometry(w, h, d));
  const mat = new THREE.LineBasicMaterial({ color: "#0e636b", transparent: true, opacity: 0.75 });
  const lines = new THREE.LineSegments(geo, mat);
  lines.position.set(cx, cy, cz);
  lines.userData.excludeFromFit = true;
  lines.userData.isSectionBoxHelper = true;
  return lines;
}

export function filterStoreyVisibility(root, visibleFloorsSet) {
  if (!root || !visibleFloorsSet) return;
  root.traverse((o) => {
    const ud = o.userData || {};
    if (Array.isArray(ud.floorIndices)) {
      o.visible = ud.floorIndices.some((fi) => visibleFloorsSet.has(fi));
    } else if (typeof ud.floorIndex === "number") {
      o.visible = visibleFloorsSet.has(ud.floorIndex);
    }
  });
}
