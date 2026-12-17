// node scripts/test_signin_top_level.mjs — sign-in opens TOP-LEVEL with the native-app flow (no portal pane),
// and legacy /marketplace routes redirect cleanly to /settings#account-ai.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { startThenOpen } from "../frontend/src/lib/signInStart.js";

const src = (p) => readFileSync(new URL(`../frontend/src/${p}`, import.meta.url), "utf8");
let n = 0;
const ok = (c, m) => { assert.ok(c, m); n++; };

// startSignIn: the server's authorize URL (PKCE + loopback), opened with openExternal
const account = src("lib/account.js");
const body = account.slice(account.indexOf("export async function startSignIn"), account.indexOf("export async function signOut"));
ok(/startThenOpen\(/.test(body) && /api\.accountStart\(/.test(body) && /openExternal/.test(body), "startSignIn uses accountStart + openExternal");
ok(!/openPortal\(/.test(body), "startSignIn never opens a portal pane");
// openExternal: the system browser in the desktop shell, a new top-level tab otherwise
ok(/window\.open\(url, "_blank"/.test(account) && /opener\?\.openUrl/.test(account), "openExternal is top-level");
// /marketplace redirects to /settings#account-ai
ok(/path="\/marketplace" element=\{<Navigate to="\/settings#account-ai" replace \/>\}/.test(src("main.jsx")), "legacy /marketplace redirects to /settings#account-ai");

// startThenOpen opens only a real authorize URL, top-level
const opened = [];
await startThenOpen(async () => ({ authorize_url: "https://accounts.google.com/o/oauth2/v2/auth?client_id=opentakeoff&code_challenge=x" }),
  async (u) => opened.push(u), "signin");
assert.deepEqual(opened, ["https://accounts.google.com/o/oauth2/v2/auth?client_id=opentakeoff&code_challenge=x"]); n++;
await assert.rejects(startThenOpen(async () => ({ authorize_url: "/marketplace?intent=signin" }), async (u) => opened.push(u)));
assert.equal(opened.length, 1); n++;
console.log(`test_signin_top_level: ${n} assertions passed`);
