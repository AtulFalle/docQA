import { ConflictException, GoneException, HttpException, NotFoundException } from '@nestjs/common';
import { type PinoLogger } from 'nestjs-pino';
import { type Principal } from '../auth/principal';
import { type PrismaService } from '../prisma/prisma.service';
import { type ObjectStorage, type StoredPart } from '../storage/object-storage';
import { PART_SIZE_BYTES } from './upload-limits';
import { type SessionRow, type UploadStore } from './upload.store';
import { UploadsService } from './uploads.service';

const principal: Principal = { tenantId: 't-1', userId: 'u-1', role: 'member', groupIds: [] };
const logger = { setContext: jest.fn(), info: jest.fn() } as unknown as PinoLogger;
const SIZE = PART_SIZE_BYTES + 100;
const body = {
    filename: 'big.pdf',
    sizeBytes: SIZE,
    mimeType: 'application/pdf' as const,
    sha256: 'b'.repeat(64),
};
const idle = {
    storageBytes: 0,
    documents: 0,
    userUploadsInProgress: 0,
    tenantUploadsInProgress: 0,
    queuedJobs: 0,
};

function session(overrides: Partial<SessionRow> = {}): SessionRow {
    return {
        id: 'up-1',
        userId: 'u-1',
        declaredFilename: 'big.pdf',
        declaredSizeBytes: BigInt(SIZE),
        declaredMime: 'application/pdf',
        objectKey: 'quarantine/t-1/up-1',
        s3UploadId: 's3-1',
        partSizeBytes: PART_SIZE_BYTES,
        status: 'initiated',
        expiresAt: new Date(Date.now() + 60_000),
        documentVersionId: null,
        ...overrides,
    };
}

const bothParts: StoredPart[] = [
    { partNumber: 1, etag: 'e1', sizeBytes: PART_SIZE_BYTES },
    { partNumber: 2, etag: 'e2', sizeBytes: 100 },
];

function setup(row: SessionRow | null = session()) {
    const store = {
        duplicateTitle: jest.fn(async (): Promise<string | undefined> => undefined),
        settings: jest.fn(async () => null),
        usage: jest.fn(async () => idle),
        createSession: jest.fn(async () => undefined),
        session: jest.fn(async () => row),
        setStatus: jest.fn(async () => undefined),
        created: jest.fn(async () => null),
        createDocument: jest.fn(async () => ({
            documentId: 'd-1',
            documentVersionId: 'v-1',
            jobId: 'j-1',
            status: 'pending',
        })),
    };
    const storage = {
        createMultipart: jest.fn(async () => 's3-1'),
        presignParts: jest.fn(async (_k: string, _u: string, parts: number[]) =>
            parts.map((partNumber) => ({
                partNumber,
                url: `http://web.test/docqa-raw/p${partNumber}`,
            })),
        ),
        listParts: jest.fn(async (): Promise<StoredPart[]> => bothParts),
        complete: jest.fn(async () => undefined),
        size: jest.fn(async () => SIZE),
        abort: jest.fn(async () => undefined),
    };
    const prisma = {
        withTenant: jest.fn(async (_t: string, fn: (tx: unknown) => Promise<unknown>) => fn({})),
    } as unknown as PrismaService;
    const service = new UploadsService(
        prisma,
        store as unknown as UploadStore,
        storage as unknown as ObjectStorage,
        logger,
    );
    return { store, storage, service };
}

describe('UploadsService', () => {
    it('starts a multipart upload in quarantine and returns a URL per part', async () => {
        const { store, storage, service } = setup();

        const plan = await service.start(principal, body);

        expect(plan.partCount).toBe(2);
        expect(plan.uploadedParts).toEqual([]);
        expect(plan.partUrls.map((p) => p.partNumber)).toEqual([1, 2]);
        expect(storage.createMultipart).toHaveBeenCalledWith(
            expect.stringMatching(/^quarantine\/t-1\/[0-9a-f-]{36}$/),
            'application/pdf',
        );
        expect(store.createSession).toHaveBeenCalledWith(
            {},
            't-1',
            expect.objectContaining({ s3UploadId: 's3-1', sha256: body.sha256, sizeBytes: SIZE }),
        );
    });

    it('refuses content the tenant already has, before touching storage', async () => {
        const { store, storage, service } = setup();
        store.duplicateTitle.mockResolvedValueOnce('Leave policy');

        await expect(service.start(principal, body)).rejects.toBeInstanceOf(ConflictException);
        expect(storage.createMultipart).not.toHaveBeenCalled();
    });

    it('resumes with URLs only for the parts storage does not have', async () => {
        const { storage, service } = setup();
        storage.listParts.mockResolvedValueOnce([bothParts[0]]);

        const plan = await service.plan(principal, 'up-1');

        expect(plan.uploadedParts).toEqual([1]);
        expect(plan.partUrls.map((p) => p.partNumber)).toEqual([2]);
    });

    it('completes a fully uploaded file into a document, version and queued job', async () => {
        const { store, storage, service } = setup();

        const result = await service.complete(principal, 'up-1', { visibility: 'tenant' });

        expect(result).toEqual({
            documentId: 'd-1',
            documentVersionId: 'v-1',
            jobId: 'j-1',
            status: 'pending',
        });
        expect(storage.complete).toHaveBeenCalledWith('quarantine/t-1/up-1', 's3-1', bothParts);
        expect(store.createDocument).toHaveBeenCalledWith({}, 't-1', expect.anything(), 'tenant');
    });

    it('refuses to complete while a part is missing or the wrong size', async () => {
        const { storage, service } = setup();
        storage.listParts.mockResolvedValueOnce([{ ...bothParts[0], sizeBytes: 5 }, bothParts[1]]);

        const err = await service.complete(principal, 'up-1', {}).catch((e: unknown) => e);

        expect(err).toBeInstanceOf(HttpException);
        expect((err as HttpException).getStatus()).toBe(409);
        expect(storage.complete).not.toHaveBeenCalled();
    });

    it('rejects a stored object whose size differs from the declared size', async () => {
        const { store, storage, service } = setup();
        storage.size.mockResolvedValueOnce(SIZE - 1);

        const err = await service.complete(principal, 'up-1', {}).catch((e: unknown) => e);

        expect((err as HttpException).getStatus()).toBe(422);
        expect(store.setStatus).toHaveBeenCalledWith({}, 'up-1', 'aborted');
        expect(store.createDocument).not.toHaveBeenCalled();
    });

    it('returns the same result when complete is called again', async () => {
        const { store, storage, service } = setup(
            session({ status: 'completed', documentVersionId: 'v-1' }),
        );
        store.created.mockResolvedValueOnce({
            documentId: 'd-1',
            documentVersionId: 'v-1',
            jobId: 'j-1',
            status: 'ready',
        } as never);

        const result = await service.complete(principal, 'up-1', {});

        expect(result.status).toBe('ready');
        expect(storage.complete).not.toHaveBeenCalled();
    });

    it("answers 404 for someone else's upload and 410 for an expired one", async () => {
        await expect(setup(null).service.plan(principal, 'up-1')).rejects.toBeInstanceOf(
            NotFoundException,
        );

        const { store, service } = setup(session({ expiresAt: new Date(Date.now() - 1) }));
        await expect(service.plan(principal, 'up-1')).rejects.toBeInstanceOf(GoneException);
        expect(store.setStatus).toHaveBeenCalledWith({}, 'up-1', 'expired');
    });

    it('cancels an upload and deletes its parts', async () => {
        const { store, storage, service } = setup();

        await service.abort(principal, 'up-1');

        expect(storage.abort).toHaveBeenCalledWith('quarantine/t-1/up-1', 's3-1');
        expect(store.setStatus).toHaveBeenCalledWith({}, 'up-1', 'aborted');
    });
});
