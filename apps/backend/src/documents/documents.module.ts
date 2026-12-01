import { Module } from '@nestjs/common';
import { AuthModule } from '../auth/auth.module';
import { DocumentAccessController } from './document-access.controller';
import { DocumentAccessService } from './document-access.service';
import { DocumentsController } from './documents.controller';
import { DocumentsService } from './documents.service';

/** Reading documents and their ingest jobs, and managing who may access them. */
@Module({
    imports: [AuthModule],
    controllers: [DocumentsController, DocumentAccessController],
    providers: [DocumentsService, DocumentAccessService],
})
export class DocumentsModule {}
