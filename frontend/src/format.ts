// Numbers arrive as exact decimal strings. They are formatted as text, never through floats.

/** Indian digit grouping: 4009747.47 -> 40,09,747.47; negatives in brackets. */
export function indian(value: string | null | undefined): string {
  if (value === null || value === undefined) return "[blank]";
  const neg = value.startsWith("-");
  const [int, frac] = (neg ? value.slice(1) : value).split(".");
  let grouped = int;
  if (int.length > 3) {
    const head = int.slice(0, -3).replace(/\B(?=(\d{2})+(?!\d))/g, ",");
    grouped = `${head},${int.slice(-3)}`;
  }
  const out = frac !== undefined ? `${grouped}.${frac}` : grouped;
  return neg ? `(${out})` : out;
}

/** A value as the review pages show it: Indian digit grouping for numbers; a date or a name as it is. */
export function display(value: string | null | undefined, unit: string | null): string {
  if (value === null || value === undefined) return "[blank]";
  if (unit === "date" || unit === "text") return value.replaceAll("_", " ");
  return indian(value);
}

export function unitLabel(unit: string | null): string {
  if (!unit) return "";
  const map: Record<string, string> = {
    "INR million": "₹ mn", "INR crore": "₹ cr", "INR lakh": "₹ lakh", INR: "₹", percent: "%", count: "",
    x: "×", "INR thousand": "₹ thousand", "INR billion": "₹ bn", date: "", text: "",
  };
  return map[unit] ?? unit;
}

export function shortTime(iso: string): string {
  return new Date(iso).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" });
}
