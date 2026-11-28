import { Body, Controller, Param, Put, UseGuards } from '@nestjs/common';
import { ApiBody, ApiOkResponse, ApiOperation, ApiResponse, ApiTags } from '@nestjs/swagger';
import { type FeedbackResponse, type SubmitFeedbackRequest } from '@docqa/contracts';
import { AuthGuard } from '../auth/auth.guard';
import { CurrentPrincipal } from '../auth/current-principal.decorator';
import { type Principal } from '../auth/principal';
import { ZodValidationPipe } from '../common/zod-validation.pipe';
import { contractRef } from '../openapi/openapi';
import { idSchema, submitFeedbackSchema } from '../queries/queries.schemas';
import { FeedbackService } from './feedback.service';

@ApiTags('feedback')
@Controller('answers')
@UseGuards(AuthGuard)
export class FeedbackController {
    constructor(private readonly feedback: FeedbackService) {}

    @Put(':answerId/feedback')
    @ApiOperation({ summary: 'Rate an answer to your own question (replaces an earlier rating)' })
    @ApiBody({ schema: contractRef('SubmitFeedbackRequest') })
    @ApiOkResponse({ schema: contractRef('FeedbackResponse') })
    @ApiResponse({
        status: 404,
        description: 'No such answer of yours',
        schema: contractRef('ApiErrorResponse'),
    })
    submit(
        @Param('answerId', new ZodValidationPipe(idSchema)) answerId: string,
        @Body(new ZodValidationPipe(submitFeedbackSchema)) body: SubmitFeedbackRequest,
        @CurrentPrincipal() principal: Principal,
    ): Promise<FeedbackResponse> {
        return this.feedback.submit(principal, answerId, body);
    }
}
