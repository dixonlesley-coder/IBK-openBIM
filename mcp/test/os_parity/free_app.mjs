// Local app for OS-parity checks without the Plan Indexer (OTP_LOCAL=1, OTP_PLAN_READING_GRANTED=0).
import { startLocalApp } from "../harness.mjs";

/** The app without Plan Indexer; resolves the harness app. */
export async function startFreeApp({ keep = false, env = {} } = {}) {
  const app = await startLocalApp({ keep, env: { ...env, OTP_PLAN_READING_GRANTED: "0", OTP_TEST_INDEXER_STANDIN: "" } });
  await app.person("POST", "/api/mcp/connect");
  return app;
}
