// Starting an AI account sign-in: ask the local server for the authorize URL, then open it in the system browser.
// When sign-in is unavailable (503 { code: "unavailable" }), nothing opens and Retry knows the intent.
export const SIGN_IN_UNAVAILABLE = "AI sign-in isn't available right now. Local takeoff and estimating still work.";

export const signInUnavailable = (e) => e?.detail?.code === "unavailable" || e?.code === "unavailable";

function unavailable(intent, cause) {
  const e = cause instanceof Error ? cause : new Error(SIGN_IN_UNAVAILABLE);
  e.message = SIGN_IN_UNAVAILABLE;
  e.code = "unavailable";
  e.retryIntent = intent;
  return e;
}

/** start(intent) -> { authorize_url }; open(url) opens it. The browser opens only with an authorize URL in hand. */
export async function startThenOpen(start, open, intent = "signin") {
  let reply;
  try {
    reply = await start(intent);
  } catch (e) {
    throw signInUnavailable(e) ? unavailable(intent, e) : e;
  }
  const url = reply?.authorize_url;
  if (typeof url !== "string" || !/^https?:\/\//.test(url)) throw unavailable(intent);
  await open(url);
  return url;
}
