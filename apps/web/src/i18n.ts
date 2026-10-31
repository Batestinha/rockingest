import portuguese from "./pt-PT.json" with { type: "json" };
import { getPreferences } from "./workspace-preferences.js";
/** Interface copy only. Interpolated names, messages and evidence retain their exact values. */
export function t(english: string, ...values: unknown[]): string {
  const template = getPreferences().language === "pt" ? ((portuguese as Record<string, string>)[english] ?? english) : english;
  // Counts read as numbers: "18,530 facts" / "18 530 factos".
  const format = (value: unknown) => typeof value === "number" && Number.isInteger(value) && Math.abs(value) >= 1000
    ? value.toLocaleString(getPreferences().language === "pt" ? "pt-PT" : "en-GB") : String(value);
  return template.replace(/\{(\d+)\}/gu, (match, index: string) => Number(index) < values.length ? format(values[Number(index)]) : match);
}
