import portuguese from "./pt-PT.json" with { type: "json" };
import { getPreferences } from "./workspace-preferences.js";
/** Interface copy only. Interpolated names, messages and evidence retain their exact values. */
export function t(english: string, ...values: unknown[]): string {
  const template = getPreferences().language === "pt" ? ((portuguese as Record<string, string>)[english] ?? english) : english;
  return template.replace(/\{(\d+)\}/gu, (match, index: string) => Number(index) < values.length ? String(values[Number(index)]) : match);
}
