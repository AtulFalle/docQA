import { type IncomingMessage, type ServerResponse } from 'node:http';
import {
    BadRequestException,
    Body,
    Controller,
    Headers,
    QueryMethod,
    Req,
    Res,
    UseGuards,
} from '@nestjs/common';
import { ApiTags } from '@nestjs/swagger';
import { type AskQuestionRequest } from '@docqa/contracts';
import { AuthGuard } from '../auth/auth.guard';
import { CurrentPrincipal } from '../auth/current-principal.decorator';
import { type Principal } from '../auth/principal';
import { ZodValidationPipe } from '../common/zod-validation.pipe';
import { REQUEST_ID_HEADER } from '../common/request-context';
import { QueriesService } from './queries.service';
import { IDEMPOTENCY_KEY, askQuestionSchema } from './queries.schemas';
import { SseChannel } from './sse-channel';

/**
 * `QUERY /api/v1/queries` (RFC 10008): a safe, idempotent request with a body, answered with
 * one streamed reply, so the browser never waits on a silent connection.
 */
@ApiTags('queries')
@Controller('queries')
@UseGuards(AuthGuard)
export class QueriesController {
    constructor(private readonly queries: QueriesService) {}

    // Documented in queries.openapi.ts: @nestjs/swagger skips the QUERY method.
    @QueryMethod()
    async ask(
        @Body(new ZodValidationPipe(askQuestionSchema)) body: AskQuestionRequest,
        @CurrentPrincipal() principal: Principal,
        @Headers('idempotency-key') idempotencyKey: string | undefined,
        @Req() req: IncomingMessage,
        @Res() res: ServerResponse,
    ): Promise<void> {
        if (idempotencyKey !== undefined && !IDEMPOTENCY_KEY.safeParse(idempotencyKey).success) {
            throw new BadRequestException('Idempotency-Key must be 8-128 letters, digits, - or _');
        }
        const requestId = String(req.headers[REQUEST_ID_HEADER.toLowerCase()] ?? '');
        await this.queries.ask(
            { question: body.question, principal, requestId, idempotencyKey },
            new SseChannel(res),
        );
    }
}
