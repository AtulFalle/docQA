import { Module } from '@nestjs/common';
import { AuthModule } from '../auth/auth.module';
import { StorageModule } from '../storage/storage.module';
import { UploadStore } from './upload.store';
import { UploadsController } from './uploads.controller';
import { UploadsService } from './uploads.service';

/** Presigned multipart uploads into object storage, ending in a queued ingest job. */
@Module({
    imports: [AuthModule, StorageModule],
    controllers: [UploadsController],
    providers: [UploadsService, UploadStore],
})
export class UploadsModule {}
