import { type ExecutionContext, UnauthorizedException } from '@nestjs/common';
import { type ConfigService } from '@nestjs/config';
import { type Env } from '../config/env';
import { AuthGuard } from './auth.guard';
import { type DevUsersService } from './dev-users.service';
import { type OidcUsersService } from './oidc-users.service';
import { type OidcClaims, type OidcVerifier } from './oidc-verifier';
import { type Principal, type RequestWithPrincipal } from './principal';

const hr: Principal = { tenantId: 't-1', userId: 'u-hr', role: 'member', groupIds: ['g-hr'] };
const claims: OidcClaims = {
    issuer: 'http://kc/realms/docqa',
    subject: 'sub-1',
    tenantId: 't-1',
    groups: ['hr'],
    isAdmin: false,
};

function guard(mode: Env['AUTH_MODE']): AuthGuard {
    const devUsers = {
        principal: async (subject: string) => (subject === 'u_hr_1' ? hr : undefined),
    } as unknown as DevUsersService;
    const verifier = {
        verify: async (token: string) => {
            if (token !== 'good') throw new UnauthorizedException('Invalid access token');
            return claims;
        },
    } as unknown as OidcVerifier;
    const oidcUsers = {
        principal: async (c: OidcClaims) => (c === claims ? hr : undefined),
    } as unknown as OidcUsersService;
    const config = { get: () => mode } as unknown as ConfigService<Env, true>;
    return new AuthGuard(devUsers, verifier, oidcUsers, config);
}

function context(headers: RequestWithPrincipal['headers']): {
    ctx: ExecutionContext;
    request: RequestWithPrincipal;
} {
    const request: RequestWithPrincipal = { headers };
    const ctx = {
        switchToHttp: () => ({ getRequest: () => request }),
    } as unknown as ExecutionContext;
    return { ctx, request };
}

describe('AuthGuard', () => {
    it('sets the principal of the seeded user named in the dev header', async () => {
        const { ctx, request } = context({ 'x-docqa-dev-user': 'u_hr_1' });
        await expect(guard('dev').canActivate(ctx)).resolves.toBe(true);
        expect(request.principal).toEqual(hr);
    });

    it.each([
        ['no header', {}],
        ['an unknown user', { 'x-docqa-dev-user': 'nobody' }],
        ['a blank header', { 'x-docqa-dev-user': '  ' }],
    ])('refuses %s', async (_name, headers) => {
        await expect(guard('dev').canActivate(context(headers).ctx)).rejects.toBeInstanceOf(
            UnauthorizedException,
        );
    });

    it('sets the principal of a valid bearer token', async () => {
        const { ctx, request } = context({ authorization: 'Bearer good' });
        await expect(guard('oidc').canActivate(ctx)).resolves.toBe(true);
        expect(request.principal).toEqual(hr);
    });

    it.each([
        ['no token', {}],
        ['a bad token', { authorization: 'Bearer forged' }],
        ['another scheme', { authorization: 'Basic good' }],
        ['only the dev header', { 'x-docqa-dev-user': 'u_hr_1' }],
    ])('in oidc mode refuses %s', async (_name, headers) => {
        await expect(guard('oidc').canActivate(context(headers).ctx)).rejects.toBeInstanceOf(
            UnauthorizedException,
        );
    });
});
