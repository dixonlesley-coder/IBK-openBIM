// Starting an AI account sign-in (frontend/src/lib/signInStart.js): the browser opens only with an authorize URL in
// hand. When the server says sign-in is unavailable (503 { code: "unavailable" }) nothing opens, the message is the
// in-app one, and Retry knows the intent.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { SIGN_IN_UNAVAILABLE, signInUnavailable, startThenOpen } from "../frontend/src/lib/signInStart.js";

let failed = 0;
async function test(name, fn) {
  try { await fn(); console.log("ok", name); } catch (e) { failed++; console.log("FAIL", name, "\n ", e?.stack || e); }
}

function serverError(status, detail) {
  return Object.assign(new Error(typeof detail === "string" ? detail : detail?.message || `${status}`), { status, detail });
}

await test("a URL from the server opens in the browser", async () => {
  const opened = [];
  const url = await startThenOpen(async (intent) => ({ authorize_url: `https://accounts.google.com/o/oauth2/auth?i=${intent}` }),
    async (u) => { opened.push(u); }, "create");
  assert.equal(url, "https://accounts.google.com/o/oauth2/auth?i=create");
  assert.deepEqual(opened, [url]);
});

for (const intent of ["signin", "create"]) {
  await test(`unavailable (${intent}): nothing opens, the in-app message, Retry with the same intent`, async () => {
    const opened = [];
    const start = async () => { throw serverError(503, { code: "unavailable", message: SIGN_IN_UNAVAILABLE }); };
    const e = await startThenOpen(start, async (u) => { opened.push(u); }, intent).then(() => null, (x) => x);
    assert.ok(e, "it throws");
    assert.equal(opened.length, 0, "the browser never opens");
    assert.equal(e.message, SIGN_IN_UNAVAILABLE);
    assert.equal(e.retryIntent, intent);
    assert.ok(signInUnavailable(e));
  });
}

await test("a reply without an authorize URL (an HTML 404 read as {}) opens nothing", async () => {
  const opened = [];
  for (const reply of [{}, null, { authorize_url: "" }, { authorize_url: "javascript:alert(1)" }]) {
    const e = await startThenOpen(async () => reply, async (u) => { opened.push(u); }, "signin").then(() => null, (x) => x);
    assert.ok(e && e.retryIntent === "signin" && e.message === SIGN_IN_UNAVAILABLE);
  }
  assert.equal(opened.length, 0);
});

await test("other refusals keep their own message and offer no Retry", async () => {
  const opened = [];
  const e = await startThenOpen(async () => { throw serverError(403, { code: "not_allowed", message: "Your account can't use this app yet." }); },
    async (u) => { opened.push(u); }).then(() => null, (x) => x);
  assert.equal(e.message, "Your account can't use this app yet.");
  assert.equal(e.retryIntent, undefined);
  assert.equal(opened.length, 0);
});

await test("every Sign in / Create an account surface offers Retry", () => {
  for (const f of ["components/FirstRunAccount.jsx", "components/AccountAiTab.jsx"]) {
    const src = readFileSync(new URL(`../frontend/src/${f}`, import.meta.url), "utf8");
    assert.match(src, /retryIntent/, f);
    assert.match(src, />\{tx\("Retry"\)\}</, f);
  }
  const account = readFileSync(new URL("../frontend/src/lib/account.js", import.meta.url), "utf8");
  const signIn = account.slice(account.indexOf("export async function startSignIn"), account.indexOf("export async function signOut"));
  assert.match(signIn, /openExternal/);
  assert.doesNotMatch(signIn, /openPortal\(/);
});

if (failed) { console.log(`${failed} failed`); process.exit(1); }
console.log("signin start: all passed");
