import { Module } from '@nestjs/common';
import { ObjectStorage } from './object-storage';

/** S3-compatible object storage (RustFS locally). */
@Module({
    providers: [ObjectStorage],
    exports: [ObjectStorage],
})
export class StorageModule {}
