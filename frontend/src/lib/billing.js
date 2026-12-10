// Workspace backup/AI readiness helpers (legacy billing/card gates removed; Google Gemini, Claude, and Google Drive Backup run directly on the user's account).
import { useEffect, useState } from "react";

export const CARD_ADDED = "spline:card-added";
const READY = { loaded: true, card_on_file: true, indexer: null, job_usd: "" };

export const billingNow = () => READY;
export function refreshBilling() { return Promise.resolve(READY); }
export function useBilling() {
  const [view] = useState(READY);
  useEffect(() => {}, []);
  return view;
}
export const needsCard = () => false;
export function watchForCard() {}
export function openAddCard() {}
