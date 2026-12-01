import { z } from 'zod';
import {
    type CreateGroupRequest,
    USER_ROLES,
    type UpdateTenantUserRequest,
} from '@docqa/contracts';

export const updateTenantUserSchema: z.ZodType<UpdateTenantUserRequest> = z
    .strictObject({
        role: z.enum(USER_ROLES).optional(),
        deactivated: z.boolean().optional(),
    })
    .refine((body) => body.role !== undefined || body.deactivated !== undefined, {
        message: 'Send role, deactivated or both',
    });

export const createGroupSchema: z.ZodType<CreateGroupRequest> = z.strictObject({
    name: z
        .string()
        .trim()
        .min(1)
        .max(255)
        .regex(/^[^/]+$/, 'Group names cannot contain "/"'),
});
