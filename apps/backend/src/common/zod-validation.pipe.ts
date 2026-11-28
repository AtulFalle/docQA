import { BadRequestException, type PipeTransform } from '@nestjs/common';
import { type ZodType } from 'zod';

/**
 * Validates a body, query or param with a zod schema typed against a @docqa/contracts model.
 * Invalid input is a 400 listing each problem as `path: message`.
 */
export class ZodValidationPipe<T> implements PipeTransform<unknown, T> {
    constructor(private readonly schema: ZodType<T>) {}

    transform(value: unknown): T {
        const result = this.schema.safeParse(value);
        if (result.success) return result.data;
        const problems = result.error.issues.map((issue) => {
            const path = issue.path.length > 0 ? issue.path.join('.') : '(body)';
            return `${path}: ${issue.message}`;
        });
        throw new BadRequestException(problems);
    }
}
