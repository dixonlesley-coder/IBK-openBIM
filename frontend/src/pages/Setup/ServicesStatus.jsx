// The services a company admin cannot fully set up from these sheets, stated honestly with the next step that works
//   AI: runs on Google Gemini or Claude via browser sign-in (or Google Cloud Vertex AI).
//   Plan Indexer: automatic plan reading runs locally on this computer.
//   Email: a connected mailbox (Gmail / Outlook) when configured.
import { useEffect, useState } from "react";
import { Link } from "react-router";
import { api } from "../../api.js";
import { StatusMark } from "../../components/set/index.js";
import { emailPossible } from "../../components/CompanySetup.jsx";
import { useAiAccount } from "../../hooks/useAiAccount.js";
import { AddFeatureAction } from "../../components/PaidFeatureLocked.jsx";
import { tx } from "../../i18n/index.js";
import { Tx } from "../../i18n/Tx.jsx";

export default function ServicesStatus({ compact = false }) {
  const ai = useAiAccount();
  const [mail, setMail] = useState(null);
  useEffect(() => {
    let live = true;
    api.mailboxes().catch(() => null).then((m) => live && setMail({ possible: emailPossible(m),
      connected: !!((m?.mine || []).length || (m?.shared || []).length) }));
    return () => { live = false; };
  }, []);
  const models = !!ai.features?.hosted_models;
  const rows = [
    {
      id: "ai", label: tx("AI"),
      status: !ai.loaded ? "progress" : models ? "done" : "needs",
      text: !ai.loaded ? tx("Checking…")
        : models ? tx("Runs on Gemini and Claude through your Google or Claude sign-in. No API keys needed.")
        : ai.error && !ai.signed_in ? <><Tx k={"Could not check AI status. See <0>Account & AI</0>"} c={[<Link to="/settings#account-ai" className="ot-link" />]} />.</>
        : !ai.signed_in ? <><Tx k={"Sign in with Google or Claude (<0>Account & AI</0>). Manual takeoff, pricing and bids work without it."} c={[<Link to="/settings#account-ai" className="ot-link" />]} /></>
        : <>{tx("Select a Google Cloud project to enable Gemini & Claude.")}{" "}<AddFeatureAction feature="hosted_models" className="ot-btn ot-btn-sm" />{" "}{tx("Manual takeoff, pricing and bids work without them.")}</>,
    },
    {
      id: "indexer", label: tx("Plan Indexer"),
      status: !ai.loaded ? "progress" : ai.features?.plan_indexer ? "done" : "none",
      text: ai.features?.plan_indexer
        ? tx("On locally: sheet numbers, titles, scales, legends, schedules and searchable text are read on this computer.")
        : tx("Local Plan Indexer reads sheet numbers, titles, scales, schedules and searchable text on this computer."),
    },
    {
      id: "mail", label: tx("Bid invites by email"),
      status: mail == null ? "progress" : mail.connected || mail.possible ? "done" : "none",
      text: mail == null ? tx("Checking…") : mail.connected ? tx("A mailbox is connected: bid invites and RFI replies come into the Inbox.")
        : mail.possible ? tx("Connect a mailbox in Company › More settings › Mail.")
        : tx("Not turned on in this copy. Upload plan sets by hand for now."),
    },
  ];
  return (
    <section className="setup-services" aria-label={tx("Services")} data-compact={compact ? "" : undefined}>
      <h3 className="set-h">{tx("Services")}</h3>
      <ul>
        {rows.map((r) => (
          <li key={r.id}>
            <StatusMark status={r.status} label={r.label} size="sm" />
            <span><b>{r.label}</b><span className="setup-services-text">{r.text}</span></span>
          </li>
        ))}
      </ul>
    </section>
  );
}
