import { Module } from '@nestjs/common';
import { AuthModule } from '../auth/auth.module';
import { DocumentsController } from './documents.controller';
import { DocumentsService } from './documents.service';

/** Reading documents and their ingest jobs. */
@Module({
    imports: [AuthModule],
    controllers: [DocumentsController],
    providers: [DocumentsService],
})
export class DocumentsModule {}
