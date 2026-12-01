import {
    Body,
    Controller,
    Delete,
    Get,
    HttpCode,
    HttpStatus,
    Param,
    Patch,
    Post,
    Put,
    UseGuards,
} from '@nestjs/common';
import {
    ApiBody,
    ApiCreatedResponse,
    ApiNoContentResponse,
    ApiOkResponse,
    ApiOperation,
    ApiResponse,
    ApiTags,
} from '@nestjs/swagger';
import {
    type CreateGroupRequest,
    type TenantGroup,
    type TenantGroupList,
    type TenantUser,
    type TenantUserList,
    type UpdateTenantUserRequest,
} from '@docqa/contracts';
import { AuthGuard } from '../auth/auth.guard';
import { CurrentPrincipal } from '../auth/current-principal.decorator';
import { type Principal } from '../auth/principal';
import { ZodValidationPipe } from '../common/zod-validation.pipe';
import { contractRef } from '../openapi/contract-ref';
import { idSchema } from '../queries/queries.schemas';
import { AdminGuard } from './admin.guard';
import { createGroupSchema, updateTenantUserSchema } from './admin.schemas';
import { AdminService } from './admin.service';

const ERROR = contractRef('ApiErrorResponse');
const id = new ZodValidationPipe(idSchema);

/** Tenant administration: users, groups and memberships. Tenant admins only; audited. */
@ApiTags('admin')
@ApiResponse({ status: 403, description: 'Not a tenant admin', schema: ERROR })
@Controller('admin')
@UseGuards(AuthGuard, AdminGuard)
export class AdminController {
    constructor(private readonly admin: AdminService) {}

    @Get('users')
    @ApiOperation({ summary: 'Users of your tenant, with their docQA group memberships' })
    @ApiOkResponse({ schema: contractRef('TenantUserList') })
    users(@CurrentPrincipal() principal: Principal): Promise<TenantUserList> {
        return this.admin.listUsers(principal);
    }

    @Patch('users/:userId')
    @ApiOperation({ summary: "Change a user's role, or deactivate or reactivate them" })
    @ApiBody({ schema: contractRef('UpdateTenantUserRequest') })
    @ApiOkResponse({ schema: contractRef('TenantUser') })
    @ApiResponse({ status: 400, description: 'Demoting or deactivating yourself', schema: ERROR })
    @ApiResponse({ status: 404, description: 'No such user in your tenant', schema: ERROR })
    updateUser(
        @Param('userId', id) userId: string,
        @Body(new ZodValidationPipe(updateTenantUserSchema)) body: UpdateTenantUserRequest,
        @CurrentPrincipal() principal: Principal,
    ): Promise<TenantUser> {
        return this.admin.updateUser(principal, userId, body);
    }

    @Get('groups')
    @ApiOperation({ summary: 'Groups of your tenant, with member counts' })
    @ApiOkResponse({ schema: contractRef('TenantGroupList') })
    groups(@CurrentPrincipal() principal: Principal): Promise<TenantGroupList> {
        return this.admin.listGroups(principal);
    }

    @Post('groups')
    @ApiOperation({ summary: 'Create a group' })
    @ApiBody({ schema: contractRef('CreateGroupRequest') })
    @ApiCreatedResponse({ schema: contractRef('TenantGroup') })
    @ApiResponse({ status: 409, description: 'A group with that name exists', schema: ERROR })
    createGroup(
        @Body(new ZodValidationPipe(createGroupSchema)) body: CreateGroupRequest,
        @CurrentPrincipal() principal: Principal,
    ): Promise<TenantGroup> {
        return this.admin.createGroup(principal, body);
    }

    @Delete('groups/:groupId')
    @HttpCode(HttpStatus.NO_CONTENT)
    @ApiOperation({ summary: 'Delete a group, its memberships and its document grants' })
    @ApiNoContentResponse()
    @ApiResponse({ status: 404, description: 'No such group in your tenant', schema: ERROR })
    deleteGroup(
        @Param('groupId', id) groupId: string,
        @CurrentPrincipal() principal: Principal,
    ): Promise<void> {
        return this.admin.deleteGroup(principal, groupId);
    }

    @Put('groups/:groupId/members/:userId')
    @HttpCode(HttpStatus.NO_CONTENT)
    @ApiOperation({ summary: 'Add a user to a group (idempotent)' })
    @ApiNoContentResponse()
    @ApiResponse({ status: 404, description: 'No such group or user', schema: ERROR })
    addMember(
        @Param('groupId', id) groupId: string,
        @Param('userId', id) userId: string,
        @CurrentPrincipal() principal: Principal,
    ): Promise<void> {
        return this.admin.addMember(principal, groupId, userId);
    }

    @Delete('groups/:groupId/members/:userId')
    @HttpCode(HttpStatus.NO_CONTENT)
    @ApiOperation({ summary: 'Remove a user from a group' })
    @ApiNoContentResponse()
    @ApiResponse({ status: 404, description: 'Not a member of that group', schema: ERROR })
    removeMember(
        @Param('groupId', id) groupId: string,
        @Param('userId', id) userId: string,
        @CurrentPrincipal() principal: Principal,
    ): Promise<void> {
        return this.admin.removeMember(principal, groupId, userId);
    }
}
