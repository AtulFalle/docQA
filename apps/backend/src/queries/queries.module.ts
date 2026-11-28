import { Module } from '@nestjs/common';
import { AiServiceModule } from '../ai-service/ai-service.module';
import { AuthModule } from '../auth/auth.module';
import { AiAnswerStream } from './ai-answer.stream';
import { QueriesController } from './queries.controller';
import { QueriesService } from './queries.service';
import { QueryLimits } from './query-limits';
import { QueryStore } from './query.store';

/** Asking questions: the QUERY stream, its limits and the queries rows. */
@Module({
    imports: [AiServiceModule, AuthModule],
    controllers: [QueriesController],
    providers: [AiAnswerStream, QueriesService, QueryLimits, QueryStore],
})
export class QueriesModule {}
