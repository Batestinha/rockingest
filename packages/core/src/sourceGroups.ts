import { z } from "zod";

// A guidebook a source is a part of (engine book_reading.arrange_book: source_guides + source_guide_parts). Parts of
// one book are found from its content (title and edition, continuing page numbers, cross-references) or set by a
// person. Packaging never decides it: the user uploads one book as several PDFs (Sintra), one book split inside a zip
// (Albarracín), and many books by one author in one zip (2026-11-21).
const Uuid = z.string().uuid();
export const SourceGuidePartSchema = z.object({
  sourceId: Uuid,
  part: z.number().int().positive(),
  // The part's area in the book (e.g. "Malveira"), when the book names one.
  area: z.string().nullable().optional()
}).strict();
export const SourceGuideSchema = z.object({
  groupId: Uuid,
  title: z.string(),
  // Empty for a group a decision emptied (its parts moved into another).
  parts: z.array(SourceGuidePartSchema),
  decidedBy: z.enum(["detection", "person"])
}).strict();
/** On an overview row (opt-in bookGroups=1): the guidebook and this source's part in it. */
export const SourceBookSchema = SourceGuideSchema.extend({ part: z.number().int().positive() }).strict();
export type SourceBook = z.infer<typeof SourceBookSchema>;
export type SourceGuide = z.infer<typeof SourceGuideSchema>;

export const SOURCE_GROUP_LIMIT = 200;
/** A person's grouping: these sources are the parts of one guidebook (in this order), or separate guidebooks that
 *  detection never puts together again. The engine audits it with the person (x-engine-actor), idempotent by requestId. */
export const SourceGroupDecisionInputSchema = z.object({
  requestId: Uuid,
  sourceIds: z.array(Uuid).min(1).max(SOURCE_GROUP_LIMIT),
  decision: z.enum(["one_guidebook", "separate"]),
  title: z.string().trim().min(1).max(200).optional(),
  order: z.array(Uuid).max(SOURCE_GROUP_LIMIT).optional()
}).strict().superRefine((value, context) => {
  if (new Set(value.sourceIds).size !== value.sourceIds.length)
    context.addIssue({ code: z.ZodIssueCode.custom, path: ["sourceIds"], message: "Each source is chosen once." });
  if (value.decision === "one_guidebook" && value.sourceIds.length < 2)
    context.addIssue({ code: z.ZodIssueCode.custom, path: ["sourceIds"], message: "One guidebook needs at least two sources." });
  if (value.decision === "separate" && (value.title !== undefined || value.order !== undefined))
    context.addIssue({ code: z.ZodIssueCode.custom, path: ["decision"], message: "Separate guidebooks take no title or part order." });
  if (value.order && (value.order.length !== value.sourceIds.length || !value.order.every((id) => value.sourceIds.includes(id))))
    context.addIssue({ code: z.ZodIssueCode.custom, path: ["order"], message: "The part order lists every chosen source once." });
});
export type SourceGroupDecisionInput = z.infer<typeof SourceGroupDecisionInputSchema>;
/** The groups after the decision, and the sources now kept separate, so the page can show the change at once. */
export const SourceGroupDecisionResultSchema = z.object({
  groups: z.array(SourceGuideSchema),
  separated: z.array(Uuid)
}).strict();
export type SourceGroupDecisionResult = z.infer<typeof SourceGroupDecisionResultSchema>;
