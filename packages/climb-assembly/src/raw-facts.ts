import {z} from 'zod';
import {ReviewedFactRevisionV1Schema} from '@batestinha/rockexplorer/climbing/spatial-observations';
/** Internal reviewed observations, never a transport envelope. The actual
 * decisions and their exact hashes remain in Rockingest's review ledger. */
export const RawFactSchema=ReviewedFactRevisionV1Schema.innerType().omit({approval:true,factSha256:true}).extend({
  approval:z.object({kind:z.enum(['fact_decision','system_derivation'])}).strict(),
}).strict();
export type SourceProjectionFact=z.infer<typeof RawFactSchema>;
