import { writeFileSync } from 'node:fs';
import { type INestApplication } from '@nestjs/common';
import { DocumentBuilder, type OpenAPIObject, SwaggerModule } from '@nestjs/swagger';
import { QUERIES_PATH, QUERY_OPERATION } from '../queries/queries.openapi';

export { type ContractName, contractRef } from './contract-ref';

/** Builds the public API's OpenAPI document from the controllers' decorators. */
export function buildOpenApiDocument(app: INestApplication): OpenAPIObject {
    const config = new DocumentBuilder()
        .setTitle('docQA API')
        .setDescription('Public API of the docQA backend.')
        .setVersion('1')
        .build();
    const document = SwaggerModule.createDocument(app, config);
    addQueryOperations(document);
    return document;
}

/** Adds the QUERY operations @nestjs/swagger cannot see (OpenAPI 3.2 `query` path items). */
export function addQueryOperations(document: OpenAPIObject): void {
    const paths = document.paths as Record<string, Record<string, unknown> | undefined>;
    paths[QUERIES_PATH] = { ...paths[QUERIES_PATH], query: QUERY_OPERATION };
}

/** Writes the document as indented JSON so the committed copy diffs cleanly. */
export function writeOpenApiDocument(app: INestApplication, path: string): void {
    writeFileSync(path, `${JSON.stringify(buildOpenApiDocument(app), null, 2)}\n`, 'utf8');
}
