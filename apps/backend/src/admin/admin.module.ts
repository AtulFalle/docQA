import { Module } from '@nestjs/common';
import { AuthModule } from '../auth/auth.module';
import { AdminController } from './admin.controller';
import { AdminGuard } from './admin.guard';
import { AdminService } from './admin.service';

/** Tenant administration: users, groups and memberships (tenant admins only). */
@Module({
    imports: [AuthModule],
    controllers: [AdminController],
    providers: [AdminGuard, AdminService],
})
export class AdminModule {}
