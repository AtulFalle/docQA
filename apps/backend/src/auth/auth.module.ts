import { Module } from '@nestjs/common';
import { AuthGuard } from './auth.guard';
import { DevUsersController } from './dev-users.controller';
import { DevUsersService } from './dev-users.service';
import { OidcUsersService } from './oidc-users.service';
import { OidcVerifier } from './oidc-verifier';

/** Who is asking: the auth guard (Keycloak tokens, or dev users locally) and the dev user list. */
@Module({
    controllers: [DevUsersController],
    providers: [AuthGuard, DevUsersService, OidcVerifier, OidcUsersService],
    exports: [AuthGuard, DevUsersService, OidcVerifier, OidcUsersService],
})
export class AuthModule {}
