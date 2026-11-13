import {z} from 'zod';

/** Categories are editable records; their names and IDs never select application behaviour. */
export const SourceCategorySchema=z.object({id:z.string().uuid(),name:z.string().trim().min(1).max(80),
  description:z.string().max(500),position:z.number().int().min(0).max(10000),archived:z.boolean(),revision:z.number().int().positive()}).strict();
export const SourceCategoryInputSchema=SourceCategorySchema.omit({id:true,revision:true}).extend({
  expectedRevision:z.number().int().positive().nullable()}).strict();
export const SourceCategoryListSchema=z.object({items:z.array(SourceCategorySchema)}).strict();
const CategoryIdsSchema=z.array(z.string().uuid()).max(50).refine(ids=>new Set(ids.map(id=>id.toLowerCase())).size===ids.length,'Choose each category only once.');
export const SourceCategoryAssignmentSchema=z.object({sourceId:z.string().uuid(),categoryIds:CategoryIdsSchema}).strict();
export const SourceCategoryAssignmentInputSchema=z.object({categoryIds:CategoryIdsSchema,expectedCategoryIds:CategoryIdsSchema}).strict();
export type SourceCategory=z.infer<typeof SourceCategorySchema>;
export type SourceCategoryInput=z.infer<typeof SourceCategoryInputSchema>;
