import { Injectable, UnauthorizedException } from '@nestjs/common';
import { type UserRole } from '@docqa/contracts';
import { PrismaService } from '../prisma/prisma.service';
import { type OidcClaims } from './oidc-verifier';
import { type Principal } from './principal';

/** How long a resolved principal is reused before the database is read again. */
const CACHE_TTL_MS = 60_000;
const CACHE_MAX = 10_000;

interface Cached {
    principal: Principal;
    expiresAt: number;
}

/**
 * Turns verified token claims into the principal a request acts for.
 *
 * The tenant comes from the token's `tenant_id` claim, and every read and write runs inside that
 * tenant's RLS context, so a token can only ever reach its own tenant's rows. The user row is
 * created on first sign-in (keyed by issuer and subject) and its email, name and role follow the
 * token. Group names in the token resolve to the tenant's groups of the same name; names with no
 * group in the tenant are ignored. Results are cached for a minute per token identity.
 */
@Injectable()
export class OidcUsersService {
    private readonly cache = new Map<string, Cached>();

    constructor(private readonly prisma: PrismaService) {}

    async principal(claims: OidcClaims, now: number = Date.now()): Promise<Principal> {
        const key = cacheKey(claims);
        const hit = this.cache.get(key);
        if (hit && hit.expiresAt > now) return hit.principal;
        const principal = await this.resolve(claims);
        if (this.cache.size >= CACHE_MAX) this.cache.clear();
        this.cache.set(key, { principal, expiresAt: now + CACHE_TTL_MS });
        return principal;
    }

    private resolve(claims: OidcClaims): Promise<Principal> {
        const { tenantId } = claims;
        return this.prisma.withTenant(tenantId, async (tx) => {
            const tenant = await tx.tenant.findUnique({
                where: { id: tenantId },
                select: { status: true, deletedAt: true },
            });
            if (!tenant || tenant.deletedAt || tenant.status !== 'active') {
                throw new UnauthorizedException('Unknown or inactive tenant');
            }
            const role: UserRole = claims.isAdmin ? 'admin' : 'member';
            const profile = { email: claims.email, displayName: claims.name, role };
            const user = await tx.user.upsert({
                where: {
                    tenantId_idpIssuer_externalSubject: {
                        tenantId,
                        idpIssuer: claims.issuer,
                        externalSubject: claims.subject,
                    },
                },
                create: {
                    tenantId,
                    idpIssuer: claims.issuer,
                    externalSubject: claims.subject,
                    lastLoginAt: new Date(),
                    ...profile,
                },
                update: { ...profile, lastLoginAt: new Date() },
                select: { id: true, deactivatedAt: true },
            });
            if (user.deactivatedAt) throw new UnauthorizedException('User is deactivated');
            const groups = claims.groups.length
                ? await tx.group.findMany({
                      where: { tenantId, name: { in: claims.groups } },
                      select: { id: true },
                  })
                : [];
            return { tenantId, userId: user.id, role, groupIds: groups.map((g) => g.id).sort() };
        });
    }
}

function cacheKey(claims: OidcClaims): string {
    const groups = [...claims.groups].sort().join(',');
    return [claims.tenantId, claims.issuer, claims.subject, claims.isAdmin, groups].join('|');
}
