import 'dotenv/config';
import {z} from 'zod';

// Evidence readers also run in workers without API transport or mutation authority.
export const storageConfig = z.object({
  STORAGE_DIR: z.string().default('./storage')
}).parse(process.env);
