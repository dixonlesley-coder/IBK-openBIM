// The Google Cloud account in the sidebar footer: who is signed in, or "Sign in with Google".
// A click opens Settings › Account & AI (signed in or OAuth unconfigured) or starts Google sign-in.
import { useNavigate } from "react-router";
import { Icon } from "../brand/icons.jsx";
import { startSignIn, useAccount } from "../lib/account.js";
import "../styles/account.css";
import { tx } from "../i18n/index.js";

export default function AccountChip({ rail }) {
  const a = useAccount();
  const nav = useNavigate();
  if (!a.loaded || !a.available) return null;
  const inside = a.state === "signed_in" || a.state === "offline";
  const title = inside ? (a.profile?.company || a.profile?.name || tx("Google Cloud")) : tx("Sign in with Google");
  const sub = inside
    ? (a.state === "offline" ? tx("Offline · last known") : a.profile?.name || a.profile?.email || tx("Google Cloud"))
    : a.state === "not_allowed" ? tx("Can't use this app yet") : tx("Not signed in");
  const onClick = () => {
    if (inside || a.state === "not_allowed" || a.google?.oauth_configured === false) {
      nav("/settings#account-ai");
      return;
    }
    startSignIn("signin").catch(() => nav("/settings#account-ai"));
  };
  return (
    <button type="button" className={`ka-chip${rail ? " is-rail" : ""}`} data-state={a.state} data-testid="account-chip" onClick={onClick}
      title={rail ? `${title} — ${sub}` : inside ? tx("Google Cloud & Vertex AI") : tx("Sign in with Google to use Gemini & Claude")}
      aria-label={tx("Google account: {{title}}, {{sub}}", { title, sub })}>
      <span className="ka-dot" aria-hidden="true" />
      {!rail && <span className="ka-chip-text"><b>{title}</b><span>{sub}</span></span>}
      {rail && <Icon name="sparkle" size={14} />}
    </button>
  );
}
