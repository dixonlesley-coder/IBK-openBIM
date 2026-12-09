// The AI account in the sidebar footer: who is signed in (Google / Claude), or "Sign in with Google".
// A click opens Settings › Account & AI (when signed in or restricted) or starts 1-click browser sign-in.
import { useNavigate } from "react-router";
import { Icon } from "../brand/icons.jsx";
import { useAccount } from "../lib/account.js";
import { accountAuthProvider, startBrowserSignIn } from "../lib/browserSignIn.js";
import "../styles/account.css";
import { tx } from "../i18n/index.js";

export default function AccountChip({ rail }) {
  const a = useAccount();
  const nav = useNavigate();
  if (!a.loaded || !a.available) return null;
  const inside = a.state === "signed_in" || a.state === "offline";
  const isClaude = accountAuthProvider(a) === "claude";
  const fallbackName = isClaude ? tx("Claude") : tx("Google (Gemini)");
  const title = inside ? (a.profile?.company || a.profile?.name || fallbackName) : tx("Sign in with Google");
  const sub = inside
    ? (a.state === "offline" ? tx("Offline · last known") : a.profile?.name || a.profile?.email || fallbackName)
    : a.state === "not_allowed" ? tx("Can't use this app yet") : tx("Not signed in");
  const onClick = () => {
    if (inside || a.state === "not_allowed") {
      nav("/settings#account-ai");
      return;
    }
    startBrowserSignIn("google").then((reply) => {
      if (reply?.mode === "pending_browser") nav("/settings#account-ai");
    }).catch(() => nav("/settings#account-ai"));
  };
  return (
    <button type="button" className={`ka-chip${rail ? " is-rail" : ""}`} data-state={a.state} data-testid="account-chip" onClick={onClick}
      title={rail ? `${title} — ${sub}` : inside ? (isClaude ? tx("Claude") : tx("Google (Gemini) & Claude")) : tx("Sign in with Google or Claude")}
      aria-label={tx("AI account: {{title}}, {{sub}}", { title, sub })}>
      <span className="ka-dot" aria-hidden="true" />
      {!rail && <span className="ka-chip-text"><b>{title}</b><span>{sub}</span></span>}
      {rail && <Icon name="sparkle" size={14} />}
    </button>
  );
}
