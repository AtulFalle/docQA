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
import { OidcUsersService } from './oidc-users.service';
import { OidcVerifier } from './oidc-verifier';
import { type Principal, type RequestWithPrincipal } from './principal';

export const DEV_USER_HEADER = 'x-docqa-dev-user';

const BEARER = /^Bearer\s+(\S+)$/i;

/**
 * Sets `request.principal` or refuses the request with 401.
 *
 * AUTH_MODE=oidc checks the Keycloak access token in `Authorization: Bearer …` and takes the
 * tenant from its `tenant_id` claim. AUTH_MODE=dev (local only) reads the seeded user named by
 * the X-Docqa-Dev-User header.
 */
@Injectable()
export class AuthGuard implements CanActivate {
    private readonly mode: Env['AUTH_MODE'];

    constructor(
        private readonly devUsers: DevUsersService,
        private readonly verifier: OidcVerifier,
        private readonly oidcUsers: OidcUsersService,
        config: ConfigService<Env, true>,
    ) {
        this.mode = config.get('AUTH_MODE', { infer: true });
    }

    async canActivate(context: ExecutionContext): Promise<boolean> {
        const request = context.switchToHttp().getRequest<RequestWithPrincipal>();
        const principal =
            this.mode === 'oidc'
                ? await this.fromToken(request)
                : await this.fromDevHeader(request);
        request.principal = principal;
        setRequestUser(principal.tenantId, principal.userId);
        return true;
    }

    private async fromToken(request: RequestWithPrincipal): Promise<Principal> {
        const token = BEARER.exec(header(request, 'authorization') ?? '')?.[1];
        if (!token) {
            throw new UnauthorizedException('Authorization: Bearer access token is required');
        }
        return this.oidcUsers.principal(await this.verifier.verify(token));
    }

    private async fromDevHeader(request: RequestWithPrincipal): Promise<Principal> {
        const raw = request.headers[DEV_USER_HEADER];
        const subject = (Array.isArray(raw) ? raw[0] : raw)?.trim();
        if (!subject) {
            throw new UnauthorizedException('X-Docqa-Dev-User header is required');
        }
        const principal = await this.devUsers.principal(subject);
        if (!principal) {
            throw new UnauthorizedException(`No seeded user '${subject}': run make seed`);
        }
        return principal;
    }
}

function header(request: RequestWithPrincipal, name: string): string | undefined {
    const raw = request.headers[name];
    return Array.isArray(raw) ? raw[0] : raw;
}
