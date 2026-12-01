import { UnauthorizedException } from '@nestjs/common';
import { type ConfigService } from '@nestjs/config';
import { createLocalJWKSet, exportJWK, generateKeyPair, type JWTPayload, SignJWT } from 'jose';
import { type Env } from '../config/env';
import { OidcVerifier } from './oidc-verifier';

const ISSUER = 'http://localhost:8180/realms/docqa';
const TENANT = 'cea06d5b-b8c3-5beb-86b7-764edfaa6703';

type KeyPair = Awaited<ReturnType<typeof generateKeyPair>>;

let realm: KeyPair;
let stranger: KeyPair;
let verifier: OidcVerifier;

const config = {
    get: (key: keyof Env) =>
        ({
            OIDC_ISSUER_URL: ISSUER,
            OIDC_JWKS_URL: undefined,
            OIDC_AUDIENCE: 'docqa-api',
            OIDC_ADMIN_ROLE: 'tenant-admin',
        })[key as string],
} as unknown as ConfigService<Env, true>;

function token(claims: JWTPayload = {}, keys: KeyPair = realm, expires = '5m'): Promise<string> {
    return new SignJWT({
        tenant_id: TENANT,
        groups: ['hr'],
        realm_access: { roles: ['default-roles-docqa'] },
        email: 'hr@example.test',
        ...claims,
    })
        .setProtectedHeader({ alg: 'RS256', kid: 'k1' })
        .setIssuer(typeof claims.iss === 'string' ? claims.iss : ISSUER)
        .setAudience(claims.aud ?? ['account', 'docqa-api'])
        .setSubject('sub-1')
        .setIssuedAt()
        .setExpirationTime(expires)
        .sign(keys.privateKey);
}

beforeAll(async () => {
    realm = await generateKeyPair('RS256');
    stranger = await generateKeyPair('RS256');
    const jwk = { ...(await exportJWK(realm.publicKey)), kid: 'k1', alg: 'RS256' };
    verifier = new OidcVerifier(config, createLocalJWKSet({ keys: [jwk] }));
});

describe('OidcVerifier', () => {
    it('returns the docQA claims of a valid token', async () => {
        await expect(verifier.verify(await token())).resolves.toEqual({
            issuer: ISSUER,
            subject: 'sub-1',
            tenantId: TENANT,
            groups: ['hr'],
            isAdmin: false,
            email: 'hr@example.test',
            name: undefined,
        });
    });

    it('makes holders of the admin realm role tenant admins', async () => {
        const admin = await token({ realm_access: { roles: ['tenant-admin'] } });
        await expect(verifier.verify(admin)).resolves.toMatchObject({ isAdmin: true });
    });

    it.each([
        ['signed by another key', () => token({}, stranger)],
        ['expired', () => token({}, realm, '-1m')],
        ['for another audience', () => token({ aud: 'other' })],
        ['from another issuer', () => token({ iss: 'http://evil/realms/docqa' })],
        ['without a tenant', () => token({ tenant_id: undefined })],
        ['with a tenant that is not a UUID', () => token({ tenant_id: 'tenant_demo' })],
        ['malformed', async () => 'not.a.jwt'],
    ])('refuses a token %s', async (_name, make) => {
        await expect(verifier.verify(await make())).rejects.toBeInstanceOf(UnauthorizedException);
    });
});
