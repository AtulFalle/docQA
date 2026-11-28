import { Module } from '@nestjs/common';
import { AuthGuard } from './auth.guard';
import { DevUsersController } from './dev-users.controller';
import { DevUsersService } from './dev-users.service';

/** Who is asking: the auth guard, and the dev user list for local development. */
@Module({
    controllers: [DevUsersController],
    providers: [AuthGuard, DevUsersService],
    exports: [AuthGuard, DevUsersService],
})
export class AuthModule {}
