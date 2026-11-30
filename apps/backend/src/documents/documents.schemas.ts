import { z } from 'zod';
import { type DocumentListQuery } from '@docqa/contracts';
import { MAX_PAGE_SIZE } from './documents.service';

export const documentListQuerySchema: z.ZodType<DocumentListQuery> = z.strictObject({
    limit: z.coerce.number().int().min(1).max(MAX_PAGE_SIZE).optional(),
    cursor: z.uuid().optional(),
});
