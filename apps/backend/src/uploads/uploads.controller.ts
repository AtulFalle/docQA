import {
    Body,
    Controller,
    Delete,
    Get,
    HttpCode,
    HttpStatus,
    Param,
    Post,
    UseGuards,
} from '@nestjs/common';
import {
    ApiAcceptedResponse,
    ApiBody,
    ApiCreatedResponse,
    ApiNoContentResponse,
    ApiOkResponse,
    ApiOperation,
    ApiResponse,
    ApiTags,
} from '@nestjs/swagger';
import {
    type CompleteUploadRequest,
    type CompleteUploadResponse,
    type StartUploadRequest,
    type UploadPlan,
} from '@docqa/contracts';
import { AuthGuard } from '../auth/auth.guard';
import { CurrentPrincipal } from '../auth/current-principal.decorator';
import { type Principal } from '../auth/principal';
import { ZodValidationPipe } from '../common/zod-validation.pipe';
import { contractRef } from '../openapi/contract-ref';
import { idSchema } from '../queries/queries.schemas';
import { completeUploadSchema, startUploadSchema } from './uploads.schemas';
import { UploadsService } from './uploads.service';

const ERROR = contractRef('ApiErrorResponse');

/** Presigned multipart uploads: start, resume, complete, cancel. File bytes never pass here. */
@ApiTags('uploads')
@Controller('uploads')
@UseGuards(AuthGuard)
export class UploadsController {
    constructor(private readonly uploads: UploadsService) {}

    @Post()
    @ApiOperation({ summary: 'Start an upload: checks limits and duplicates, returns part URLs' })
    @ApiBody({ schema: contractRef('StartUploadRequest') })
    @ApiCreatedResponse({ schema: contractRef('UploadPlan') })
    @ApiResponse({ status: 409, description: 'Same content already uploaded', schema: ERROR })
    @ApiResponse({ status: 413, description: 'File too large', schema: ERROR })
    @ApiResponse({ status: 415, description: 'Type not accepted', schema: ERROR })
    @ApiResponse({ status: 422, description: 'Storage or document quota reached', schema: ERROR })
    @ApiResponse({ status: 429, description: 'Too many uploads or queued jobs', schema: ERROR })
    start(
        @Body(new ZodValidationPipe(startUploadSchema)) body: StartUploadRequest,
        @CurrentPrincipal() principal: Principal,
    ): Promise<UploadPlan> {
        return this.uploads.start(principal, body);
    }

    @Get(':uploadId')
    @ApiOperation({ summary: 'Resume an upload: parts already stored, fresh URLs for the rest' })
    @ApiOkResponse({ schema: contractRef('UploadPlan') })
    @ApiResponse({ status: 404, description: 'No such upload of yours', schema: ERROR })
    @ApiResponse({
        status: 410,
        description: 'Upload completed, cancelled or expired',
        schema: ERROR,
    })
    plan(
        @Param('uploadId', new ZodValidationPipe(idSchema)) uploadId: string,
        @CurrentPrincipal() principal: Principal,
    ): Promise<UploadPlan> {
        return this.uploads.plan(principal, uploadId);
    }

    @Post(':uploadId/complete')
    @HttpCode(HttpStatus.ACCEPTED)
    @ApiOperation({ summary: 'Finish an upload: creates the document and queues ingestion' })
    @ApiBody({ schema: contractRef('CompleteUploadRequest') })
    @ApiAcceptedResponse({ schema: contractRef('CompleteUploadResponse') })
    @ApiResponse({ status: 409, description: 'Parts missing or the wrong size', schema: ERROR })
    @ApiResponse({ status: 410, description: 'Upload cancelled or expired', schema: ERROR })
    @ApiResponse({
        status: 422,
        description: 'Stored size differs from the declared size',
        schema: ERROR,
    })
    complete(
        @Param('uploadId', new ZodValidationPipe(idSchema)) uploadId: string,
        @Body(new ZodValidationPipe(completeUploadSchema)) body: CompleteUploadRequest,
        @CurrentPrincipal() principal: Principal,
    ): Promise<CompleteUploadResponse> {
        return this.uploads.complete(principal, uploadId, body);
    }

    @Delete(':uploadId')
    @HttpCode(HttpStatus.NO_CONTENT)
    @ApiOperation({ summary: 'Cancel an upload and delete its parts' })
    @ApiNoContentResponse()
    @ApiResponse({ status: 410, description: 'Upload already ended', schema: ERROR })
    abort(
        @Param('uploadId', new ZodValidationPipe(idSchema)) uploadId: string,
        @CurrentPrincipal() principal: Principal,
    ): Promise<void> {
        return this.uploads.abort(principal, uploadId);
    }
}
