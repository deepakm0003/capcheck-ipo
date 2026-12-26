import type { Confidence, Field } from "../types";

/** Settled by a person: not the reader ("system") and not a paragraph an AI model wrote ("ai:model"). */
export function byPerson(f: Field): boolean {
  return f.created_by !== "system" && !f.created_by.startsWith("ai:");
}

/** Status is always a symbol, a word and a colour, so it reads without colour too. */
export function FieldStatus({ f }: { f: Field }) {
  if (byPerson(f)) {
    if (f.status === "missing") return <span className="chip ok">✓ not in the document, checked by {f.created_by}</span>;
    return f.status === "corrected"
      ? <span className="chip ok">✓ corrected by {f.created_by}</span>
      : <span className="chip ok">✓ confirmed by {f.created_by}</span>;
  }
  if (notStated(f)) return <span className="chip">not stated in the document</span>;
  return <ConfidenceChip c={f.confidence} />;
}

export function ConfidenceChip({ c }: { c: Confidence }) {
  if (c === "GREEN") return <span className="chip ok">✓ verified</span>;
  if (c === "AMBER") return <span className="chip warn">! review</span>;
  return <span className="chip bad">✕ unresolved</span>;
}

/** The document itself prints NA or [●] for a value that is not critical: nothing to settle. */
export function notStated(f: Field): boolean {
  return f.status === "missing" && f.source !== null && f.criticality !== "critical";
}

export function needsReview(f: Field): boolean {
  return !byPerson(f) && f.confidence !== "GREEN" && !notStated(f);
}

/** Not critical, and the reader found it nowhere in the document: one look at the list settles them together. */
export function notFound(f: Field): boolean {
  return needsReview(f) && f.value === null && f.source === null && f.criticality !== "critical"
    && !(f.readings?.length) && f.checks_failed.every((c) => c === "no candidate found");
}

/** Read once, nothing else wrong: one look at the page settles these together. */
export function batchable(f: Field): boolean {
  return needsReview(f) && f.confidence === "AMBER" && f.value !== null && f.source !== null
    && !f.created_by.startsWith("ai:") && f.checks_failed.every((c) => c === "agreement: single location only");
}
