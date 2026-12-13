import type { Confidence, Field } from "../types";

/** Status is always a symbol, a word and a colour, so it reads without colour too. */
export function FieldStatus({ f }: { f: Field }) {
  if (f.created_by !== "system") {
    return f.status === "corrected"
      ? <span className="chip ok">✓ corrected by {f.created_by}</span>
      : <span className="chip ok">✓ confirmed by {f.created_by}</span>;
  }
  return <ConfidenceChip c={f.confidence} />;
}

export function ConfidenceChip({ c }: { c: Confidence }) {
  if (c === "GREEN") return <span className="chip ok">✓ verified</span>;
  if (c === "AMBER") return <span className="chip warn">! review</span>;
  return <span className="chip bad">✕ unresolved</span>;
}

export function needsReview(f: Field): boolean {
  return f.created_by === "system" && f.confidence !== "GREEN";
}
