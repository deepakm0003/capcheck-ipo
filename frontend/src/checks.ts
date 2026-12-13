// The verifier names its checks tersely (backend/capcheck/extract/verify.py). Reviewers read these.

const FIXED: Record<string, string> = {
  anchor: "The number is printed on the cited page, at the highlighted spot",
  round_trip: "Reading the printed figure again gives exactly this value",
  unit: "The unit is stated in the document, not assumed",
};

export function plainCheck(raw: string): string {
  if (FIXED[raw]) return FIXED[raw];
  const [kind, ...rest] = raw.split(": ");
  const text = rest.join(": ");
  if (kind === "agreement") {
    if (text === "single location only") return "Printed in one place only, so nothing confirms it: a person should check it";
    const m = /^(\d+) locations \(pages? (.+)\)$/.exec(text);
    if (m) return `Same value in ${m[1]} places (page${m[2].includes(",") ? "s" : ""} ${m[2]})`;
    if (text.startsWith("sources disagree")) return `The document prints different values: ${text.slice(18, -1)}`;
  }
  if (kind === "identity") return `Adds up: ${text}`;
  if (kind === "basis") return `Figures are ${text}`;
  if (kind === "anchor" || kind === "round_trip" || kind === "unit") return text.charAt(0).toUpperCase() + text.slice(1);
  if (kind === "label check") return `AI label check: ${text}`;
  return raw;
}
