import {
    Body,
    Controller,
    Delete,
    Get,
    HttpCode,
    HttpStatus,
    Param,
    Put,
    UseGuards,
} from '@nestjs/common';
import {
    ApiBody,
    ApiNoContentResponse,
    ApiOkResponse,
    ApiOperation,
    ApiResponse,
    ApiTags,
} from '@nestjs/swagger';
import {
    type AccessPrincipals,
    type DocumentAccess,
    type GrantDocumentAccessRequest,
} from '@docqa/contracts';
import { AuthGuard } from '../auth/auth.guard';
import { CurrentPrincipal } from '../auth/current-principal.decorator';
import { type Principal } from '../auth/principal';
import { ZodValidationPipe } from '../common/zod-validation.pipe';
import { contractRef } from '../openapi/contract-ref';
import { idSchema } from '../queries/queries.schemas';
import { DocumentAccessService } from './document-access.service';
import { grantDocumentAccessSchema } from './documents.schemas';

const ERROR = contractRef('ApiErrorResponse');
const id = new ZodValidationPipe(idSchema);

/** Who may read, edit or manage a document. Managers only; every change is audited. */
@ApiTags('documents')
@Controller()
@UseGuards(AuthGuard)
export class DocumentAccessController {
    constructor(private readonly access: DocumentAccessService) {}

    @Get('documents/:documentId/access')
    @ApiOperation({ summary: 'Grants on a document (its managers only)' })
    @ApiOkResponse({ schema: contractRef('DocumentAccess') })
    @ApiResponse({ status: 403, description: 'You can read it but not manage it', schema: ERROR })
    @ApiResponse({ status: 404, description: 'No such document you can read', schema: ERROR })
    get(
        @Param('documentId', id) documentId: string,
        @CurrentPrincipal() principal: Principal,
    ): Promise<DocumentAccess> {
        return this.access.get(principal, documentId);
    }

    @Put('documents/:documentId/access')
    @ApiOperation({ summary: "Grant a permission, replacing the principal's earlier grant" })
    @ApiBody({ schema: contractRef('GrantDocumentAccessRequest') })
    @ApiOkResponse({ schema: contractRef('DocumentAccess') })
    @ApiResponse({ status: 400, description: 'principalId missing or not allowed', schema: ERROR })
    @ApiResponse({ status: 403, description: 'You can read it but not manage it', schema: ERROR })
    @ApiResponse({ status: 404, description: 'No such document, user or group', schema: ERROR })
    @ApiResponse({ status: 409, description: 'It would leave no admin grant', schema: ERROR })
    grant(
        @Param('documentId', id) documentId: string,
        @Body(new ZodValidationPipe(grantDocumentAccessSchema)) body: GrantDocumentAccessRequest,
        @CurrentPrincipal() principal: Principal,
    ): Promise<DocumentAccess> {
        return this.access.grant(principal, documentId, body);
    }

    @Delete('documents/:documentId/access/:entryId')
    @HttpCode(HttpStatus.NO_CONTENT)
    @ApiOperation({ summary: 'Remove a grant' })
    @ApiNoContentResponse()
    @ApiResponse({ status: 403, description: 'You can read it but not manage it', schema: ERROR })
    @ApiResponse({ status: 404, description: 'No such document or grant', schema: ERROR })
    @ApiResponse({ status: 409, description: 'It would leave no admin grant', schema: ERROR })
    revoke(
        @Param('documentId', id) documentId: string,
        @Param('entryId', id) entryId: string,
        @CurrentPrincipal() principal: Principal,
    ): Promise<void> {
        return this.access.revoke(principal, documentId, entryId);
    }

    @Get('access/principals')
    @ApiOperation({ summary: 'Active users and groups of your tenant, to grant access to' })
    @ApiOkResponse({ schema: contractRef('AccessPrincipals') })
    principals(@CurrentPrincipal() principal: Principal): Promise<AccessPrincipals> {
        return this.access.principals(principal);
    }
}
