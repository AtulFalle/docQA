import { Inject, Injectable, Optional, UnauthorizedException } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { createRemoteJWKSet, errors, type JWTPayload, jwtVerify, type JWTVerifyGetKey } from 'jose';
import { type Env } from '../config/env';

/** What the backend takes from a verified Keycloak access token. */
export interface OidcClaims {
    issuer: string;
    subject: string;
    tenantId: string;
    /** Group names (Keycloak group membership mapper, not full paths). */
    groups: string[];
    isAdmin: boolean;
    email?: string;
    name?: string;
}

/** Injection token for a key source other than the realm's JWKS URL (tests). */
export const OIDC_KEYS = Symbol('OIDC_KEYS');

const ALGORITHMS = ['RS256', 'ES256', 'PS256'];
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/**
 * Verifies access tokens against the realm's published keys: signature, issuer, audience and
 * expiry, then reads the docQA claims. Keys are fetched once and cached by `jose`, and
 * re-fetched when a token names a key id it has not seen (Keycloak key rotation).
 */
@Injectable()
export class OidcVerifier {
    private readonly issuer: string;
    private readonly audience: string;
    private readonly adminRole: string;
    private readonly keys: JWTVerifyGetKey;

    constructor(
        config: ConfigService<Env, true>,
        @Optional() @Inject(OIDC_KEYS) keys?: JWTVerifyGetKey,
    ) {
        this.issuer = config.get('OIDC_ISSUER_URL', { infer: true });
        this.audience = config.get('OIDC_AUDIENCE', { infer: true });
        this.adminRole = config.get('OIDC_ADMIN_ROLE', { infer: true });
        const jwksUrl =
            config.get('OIDC_JWKS_URL', { infer: true }) ??
            `${this.issuer}/protocol/openid-connect/certs`;
        this.keys = keys ?? createRemoteJWKSet(new URL(jwksUrl));
    }

    /** The claims of a valid access token; anything else is a 401 without details. */
    async verify(token: string): Promise<OidcClaims> {
        let payload: JWTPayload;
        try {
            ({ payload } = await jwtVerify(token, this.keys, {
                issuer: this.issuer,
                audience: this.audience,
                algorithms: ALGORITHMS,
            }));
        } catch (err) {
            throw new UnauthorizedException(
                err instanceof errors.JWTExpired ? 'Access token expired' : 'Invalid access token',
            );
        }
        return this.claims(payload);
    }

    private claims(payload: JWTPayload): OidcClaims {
        const tenantId = payload['tenant_id'];
        if (
            typeof payload.sub !== 'string' ||
            typeof tenantId !== 'string' ||
            !UUID.test(tenantId)
        ) {
            throw new UnauthorizedException('Access token has no subject or tenant');
        }
        return {
            issuer: this.issuer,
            subject: payload.sub,
            tenantId: tenantId.toLowerCase(),
            groups: strings(payload['groups']),
            isAdmin: realmRoles(payload).includes(this.adminRole),
            email: optionalString(payload['email']),
            name: optionalString(payload['name']),
        };
    }
}

function strings(value: unknown): string[] {
    return Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : [];
}

function optionalString(value: unknown): string | undefined {
    return typeof value === 'string' && value.length > 0 ? value : undefined;
}

function realmRoles(payload: JWTPayload): string[] {
    const access = payload['realm_access'];
    return typeof access === 'object' && access !== null
        ? strings((access as { roles?: unknown }).roles)
        : [];
}
