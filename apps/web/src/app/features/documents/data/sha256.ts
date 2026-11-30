import { createSHA256 } from 'hash-wasm';

/** Read size per step: memory stays flat whatever the file size. */
const SLICE_BYTES = 8 * 1024 * 1024;

/**
 * Lowercase hex SHA-256 of a file, read in 8 MiB slices so a 1 GiB file never sits in memory.
 * `onProgress` gets the bytes hashed so far. Stops early when `signal` aborts.
 */
export async function sha256OfFile(
    file: Blob,
    onProgress: (bytes: number) => void = () => undefined,
    signal?: AbortSignal,
): Promise<string> {
    const hasher = await createSHA256();
    hasher.init();
    for (let offset = 0; offset < file.size; offset += SLICE_BYTES) {
        signal?.throwIfAborted();
        const slice = file.slice(offset, Math.min(offset + SLICE_BYTES, file.size));
        hasher.update(new Uint8Array(await slice.arrayBuffer()));
        onProgress(Math.min(offset + SLICE_BYTES, file.size));
    }
    return hasher.digest('hex');
}
