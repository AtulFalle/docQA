import { HttpErrorResponse } from '@angular/common/http';
import { sha256OfFile } from './sha256';
import { describeError, fileFingerprint, formatBytes, uploadMimeType } from './upload.utils';

describe('upload utils', () => {
    it('accepts PDF, text and Markdown by type or extension', () => {
        expect(uploadMimeType({ name: 'a.pdf', type: 'application/pdf' })).toBe('application/pdf');
        expect(uploadMimeType({ name: 'notes.md', type: '' })).toBe('text/markdown');
        expect(uploadMimeType({ name: 'README.MARKDOWN', type: '' })).toBe('text/markdown');
        expect(uploadMimeType({ name: 'a.txt', type: 'text/plain' })).toBe('text/plain');
        expect(uploadMimeType({ name: 'photo.png', type: 'image/png' })).toBeNull();
        expect(uploadMimeType({ name: 'archive', type: '' })).toBeNull();
    });

    it('fingerprints a file by name, size and modification time', () => {
        expect(fileFingerprint({ name: 'a.pdf', size: 10, lastModified: 5 })).toBe('a.pdf|10|5');
    });

    it('reads the API error code and message', () => {
        const err = new HttpErrorResponse({
            status: 409,
            error: { statusCode: 409, error: 'duplicate_content', message: 'Already uploaded' },
        });
        expect(describeError(err)).toEqual({
            code: 'duplicate_content',
            message: 'Already uploaded',
        });
        expect(describeError(new HttpErrorResponse({ status: 0 })).code).toBe('network');
        expect(describeError(new Error('boom'))).toEqual({ code: 'error', message: 'boom' });
        expect(describeError('?').code).toBe('error');
    });

    it('formats sizes', () => {
        expect(formatBytes(512)).toBe('512 B');
        expect(formatBytes(1536)).toBe('1.5 KB');
        expect(formatBytes(1024 ** 3)).toBe('1.0 GB');
    });

    it('hashes a file in slices to the standard SHA-256', async () => {
        // jsdom's Blob has no arrayBuffer(); browsers do, so the test uses a stand-in.
        const bytes = new TextEncoder().encode('abc');
        const file = {
            size: bytes.length,
            slice: (start: number, end: number) => ({
                arrayBuffer: async () => bytes.slice(start, end).buffer,
            }),
        } as unknown as Blob;
        const progress: number[] = [];

        const hash = await sha256OfFile(file, (b) => progress.push(b));

        expect(hash).toBe('ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
        expect(progress).toEqual([3]);
    });
});
