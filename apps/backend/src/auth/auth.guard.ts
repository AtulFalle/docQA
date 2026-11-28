import {
    type CanActivate,
    type ExecutionContext,
    Injectable,
    UnauthorizedException,
} from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { setRequestUser } from '../common/request-context';
import { type Env } from '../config/env';
import { DevUsersService } from './dev-users.service';
import { type RequestWithPrincipal } from './principal';

export const DEV_USER_HEADER = 'x-docqa-dev-user';

/**
 * Sets `request.principal` or refuses the request with 401.
 *
 * AUTH_MODE=dev (local only) reads the seeded user named by the X-Docqa-Dev-User header.
 * AUTH_MODE=oidc is the Keycloak session (M8); until it exists every request is refused.
 */
@Injectable()
export class AuthGuard implements CanActivate {
    private readonly mode: Env['AUTH_MODE'];

    constructor(
        private readonly devUsers: DevUsersService,
        config: ConfigService<Env, true>,
    ) {
        this.mode = config.get('AUTH_MODE', { infer: true });
    }

    async canActivate(context: ExecutionContext): Promise<boolean> {
        const request = context.switchToHttp().getRequest<RequestWithPrincipal>();
        if (this.mode !== 'dev') {
            throw new UnauthorizedException('Sign-in is not available yet (AUTH_MODE=oidc)');
        }
        const raw = request.headers[DEV_USER_HEADER];
        const subject = (Array.isArray(raw) ? raw[0] : raw)?.trim();
        if (!subject) {
            throw new UnauthorizedException('X-Docqa-Dev-User header is required');
        }
        const principal = await this.devUsers.principal(subject);
        if (!principal) {
            throw new UnauthorizedException(`No seeded user '${subject}': run make seed`);
        }
        request.principal = principal;
        setRequestUser(principal.tenantId, principal.userId);
        return true;
    }
}
