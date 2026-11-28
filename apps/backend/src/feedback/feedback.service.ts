import { Injectable, NotFoundException } from '@nestjs/common';
import { type FeedbackResponse, type SubmitFeedbackRequest } from '@docqa/contracts';
import { type Principal } from '../auth/principal';
import { PrismaService } from '../prisma/prisma.service';
import { QueryMetrics } from '../queries/queries.metrics';
import { LangfuseScores } from './langfuse-scores';

/** A user rates an answer to their own question; rating again replaces the earlier rating. */
@Injectable()
export class FeedbackService {
    private readonly metrics = new QueryMetrics();

    constructor(
        private readonly prisma: PrismaService,
        private readonly scores: LangfuseScores,
    ) {}

    async submit(
        principal: Principal,
        answerId: string,
        body: SubmitFeedbackRequest,
    ): Promise<FeedbackResponse> {
        const { tenantId, userId } = principal;
        const queryId = await this.prisma.withTenant(
            tenantId,
            async (tx) => {
                const answer = await tx.answer.findFirst({
                    where: { id: answerId, query: { userId } },
                    select: { queryId: true },
                });
                if (!answer) throw new NotFoundException('Answer not found');
                const data = { rating: body.rating, comment: body.comment ?? null };
                await tx.feedback.upsert({
                    where: { tenantId_answerId_userId: { tenantId, answerId, userId } },
                    create: { tenantId, answerId, userId, ...data },
                    update: data,
                });
                return answer.queryId;
            },
            { userId },
        );
        this.metrics.rated(body.rating);
        await this.scores.score(queryId, body.rating === 'up');
        return {
            answerId,
            rating: body.rating,
            ...(body.comment ? { comment: body.comment } : {}),
        };
    }
}
