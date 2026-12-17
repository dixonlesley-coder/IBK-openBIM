// Hand-off for plan files dropped somewhere other than the New project form (the projects
// page's drop zone): the dropper stashes them, New project takes them once on mount. In
// memory only — File objects never touch storage, and a reload simply drops them.
let pending = [];
export const PLAN_FILE = /\.(pdf|zip|dwg|dxf|png|jpg|jpeg)$/i;   // a DWG/DXF drawing is converted to a 1-sheet-per-page vector PDF on upload
export function stashPlanFiles(files) { pending = Array.from(files || []).filter((f) => PLAN_FILE.test(f.name)); return pending.length; }
export function takePlanFiles() { const out = pending; pending = []; return out; }
