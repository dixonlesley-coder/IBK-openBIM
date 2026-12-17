// First-run copy must describe Local Plan Indexer without paid upsell and the overview's "not yet" count must name what it counts.
import fs from "node:fs";
import assert from "node:assert/strict";

const np = fs.readFileSync(new URL("../frontend/src/pages/NewProject.jsx", import.meta.url), "utf8");
assert.ok(!/Both are free, without AI/.test(np), "New project uses accurate Local Plan Indexer copy");
assert.ok(/Local Plan Indexer reads sheet numbers/.test(np), "New project names Local Plan Indexer");
assert.ok(!/5¢ a drawing page/.test(np), "no legacy per-page billing copy");

const home = fs.readFileSync(new URL("../frontend/src/pages/project/HomeTab.jsx", import.meta.url), "utf8");
assert.ok(!/\$\{notYet\.length\} once the estimate has lines/.test(home), "a bare number reads as '5 once the estimate has lines'");
assert.ok(/plural\(notYet\.length, "check"\)\} once the estimate has lines/.test(home));
console.log("ok  first-run copy\n1 passed");
