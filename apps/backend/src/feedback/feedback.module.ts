import { Module } from '@nestjs/common';
import { AuthModule } from '../auth/auth.module';
import { FeedbackController } from './feedback.controller';
import { FeedbackService } from './feedback.service';
import { LangfuseScores } from './langfuse-scores';

/** Ratings on answers, stored in Postgres and sent to Langfuse as scores. */
@Module({
    imports: [AuthModule],
    controllers: [FeedbackController],
    providers: [FeedbackService, LangfuseScores],
})
export class FeedbackModule {}
