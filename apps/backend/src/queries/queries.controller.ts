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
import {
    ApiBody,
    ApiHeader,
    ApiOkResponse,
    ApiOperation,
    ApiProduces,
    ApiResponse,
    ApiTags,
} from '@nestjs/swagger';
import { type AskQuestionRequest } from '@docqa/contracts';
import { AuthGuard } from '../auth/auth.guard';
import { CurrentPrincipal } from '../auth/current-principal.decorator';
import { type Principal } from '../auth/principal';
import { ZodValidationPipe } from '../common/zod-validation.pipe';
import { REQUEST_ID_HEADER } from '../common/request-context';
import { contractRef } from '../openapi/openapi';
import { QueriesService } from './queries.service';
import { IDEMPOTENCY_KEY, askQuestionSchema } from './queries.schemas';
import { SseChannel } from './sse-channel';

const STREAM_DESCRIPTION =
    'Server-sent events, in order: `query` (QueryStartedEvent) once the question is stored, ' +
    '`delta` (AnswerDeltaEvent) with raw model text as it is written, then `done` (QueryAnswer) ' +
    'or `error` (ApiErrorResponse). A `: ping` comment is sent every 15 s.';

/**
 * `QUERY /api/v1/queries` (RFC 10008): a safe, idempotent request with a body, answered with
 * one streamed reply, so the browser never waits on a silent connection.
 */
@ApiTags('queries')
@Controller('queries')
@UseGuards(AuthGuard)
export class QueriesController {
    constructor(private readonly queries: QueriesService) {}

    @QueryMethod()
    @ApiOperation({ summary: 'Ask a question; the answer streams back as server-sent events' })
    @ApiHeader({ name: 'X-Docqa-Dev-User', required: false, description: 'AUTH_MODE=dev only' })
    @ApiHeader({
        name: 'Idempotency-Key',
        required: false,
        description: 'Replays a retried question',
    })
    @ApiBody({ schema: contractRef('AskQuestionRequest') })
    @ApiProduces('text/event-stream')
    @ApiOkResponse({
        description: STREAM_DESCRIPTION,
        content: {
            'text/event-stream': {
                schema: {
                    oneOf: [
                        contractRef('QueryStartedEvent'),
                        contractRef('AnswerDeltaEvent'),
                        contractRef('QueryAnswer'),
                        contractRef('ApiErrorResponse'),
                    ],
                },
            },
        },
    })
    @ApiResponse({
        status: 400,
        description: 'Invalid question',
        schema: contractRef('ApiErrorResponse'),
    })
    @ApiResponse({
        status: 401,
        description: 'Not signed in',
        schema: contractRef('ApiErrorResponse'),
    })
    @ApiResponse({
        status: 409,
        description: 'Same Idempotency-Key still running',
        schema: contractRef('ApiErrorResponse'),
    })
    @ApiResponse({
        status: 429,
        description: 'Too many questions',
        schema: contractRef('ApiErrorResponse'),
    })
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
