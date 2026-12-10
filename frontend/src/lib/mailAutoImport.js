// What the Inbox summary and the mailbox settings say about automatic job mail.
// Job-mail ingestion uses the active Google Gemini / Claude AI sign-in. Label / folder mode and reading work locally.
import { tx } from "../i18n/index.js";

/** The Auto-import cell of the Inbox summary. `paid` = { loaded, added } from useAiAccount (mail_ingestion). */
export function autoImportCell(auto, paid = {}) {
  if (paid.loaded && !paid.added) return { value: "Off", tone: "muted", note: tx("sign in with Google or Claude") };
  const value = auto === "on" ? "On" : auto === "off" ? "Off" : auto === "actions_off" ? "Inbox actions off" : "—";
  return { value, tone: auto === "on" ? "accent" : "muted", note: auto === "on" ? tx("invites become projects") : tx("invites wait for you") };
}

/** Whether the Inbox summary shows the mail it has rather than "No mail yet / Not set up". */
export function inboxHasMail({ connected = false, messages = 0, total = 0, ingestion = false } = {}) {
  return Boolean(connected || messages > 0 || total > 0 || ingestion);
}

/** The line shown when the person comes back from a provider's consent page connected. */
export function connectedNotice(paid = {}) {
  return paid.loaded && !paid.added
    ? tx("Mailbox connected. Sign in with Google or Claude in Settings › Account & AI and job mail is read and filed on its own, or choose \"Only mail in one label or folder\" to bring in a label's mail.")
    : tx("Mailbox connected. Job mail from the last two weeks is coming into the Inbox now.");
}
