import {
    Controller,
    Delete,
    Get,
    HttpCode,
    HttpStatus,
    Param,
    Query,
    UseGuards,
} from '@nestjs/common';
import {
    ApiNoContentResponse,
    ApiOkResponse,
    ApiOperation,
    ApiQuery,
    ApiResponse,
    ApiTags,
} from '@nestjs/swagger';
import { type DocumentListQuery, type DocumentPage, type JobProgress } from '@docqa/contracts';
import { AuthGuard } from '../auth/auth.guard';
import { CurrentPrincipal } from '../auth/current-principal.decorator';
import { type Principal } from '../auth/principal';
import { ZodValidationPipe } from '../common/zod-validation.pipe';
import { contractRef } from '../openapi/contract-ref';
import { idSchema } from '../queries/queries.schemas';
import { documentListQuerySchema } from './documents.schemas';
import { DocumentsService } from './documents.service';

@ApiTags('documents')
@Controller()
@UseGuards(AuthGuard)
export class DocumentsController {
    constructor(private readonly documents: DocumentsService) {}

    @Get('documents')
    @ApiOperation({ summary: 'Documents you can read, newest first, with ingestion status' })
    @ApiQuery({ name: 'limit', required: false, type: Number })
    @ApiQuery({ name: 'cursor', required: false, type: String })
    @ApiOkResponse({ schema: contractRef('DocumentPage') })
    list(
        @Query(new ZodValidationPipe(documentListQuerySchema)) query: DocumentListQuery,
        @CurrentPrincipal() principal: Principal,
    ): Promise<DocumentPage> {
        return this.documents.list(principal, query);
    }

    @Delete('documents/:documentId')
    @HttpCode(HttpStatus.NO_CONTENT)
    @ApiOperation({
        summary: 'Delete a document: hidden at once, purged after 30 days (its managers only)',
    })
    @ApiNoContentResponse()
    @ApiResponse({
        status: 403,
        description: 'You can read it but not manage it',
        schema: contractRef('ApiErrorResponse'),
    })
    @ApiResponse({
        status: 404,
        description: 'No such document you can read',
        schema: contractRef('ApiErrorResponse'),
    })
    delete(
        @Param('documentId', new ZodValidationPipe(idSchema)) documentId: string,
        @CurrentPrincipal() principal: Principal,
    ): Promise<void> {
        return this.documents.delete(principal, documentId);
    }

    @Get('jobs/:jobId')
    @ApiOperation({ summary: 'Progress of a job you started' })
    @ApiOkResponse({ schema: contractRef('JobProgress') })
    @ApiResponse({
        status: 404,
        description: 'No such job of yours',
        schema: contractRef('ApiErrorResponse'),
    })
    job(
        @Param('jobId', new ZodValidationPipe(idSchema)) jobId: string,
        @CurrentPrincipal() principal: Principal,
    ): Promise<JobProgress> {
        return this.documents.job(principal, jobId);
    }
}
