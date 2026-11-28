import { BadRequestException } from '@nestjs/common';
import { z } from 'zod';
import { ZodValidationPipe } from './zod-validation.pipe';

describe('ZodValidationPipe', () => {
    const pipe = new ZodValidationPipe(z.strictObject({ question: z.string().min(1) }));

    it('returns the parsed value', () => {
        expect(pipe.transform({ question: 'why?' })).toEqual({ question: 'why?' });
    });

    it('rejects invalid input with one message per problem', () => {
        let caught: unknown;
        try {
            pipe.transform({ question: '', extra: 1 });
        } catch (err) {
            caught = err;
        }
        expect(caught).toBeInstanceOf(BadRequestException);
        const body = (caught as BadRequestException).getResponse() as { message: string[] };
        expect(body.message.some((m) => m.startsWith('question:'))).toBe(true);
        expect(body.message.length).toBe(2);
    });
});
