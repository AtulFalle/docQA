import { Controller, Get, NotFoundException } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { ApiOkResponse, ApiOperation, ApiTags } from '@nestjs/swagger';
import { type DevUser } from '@docqa/contracts';
import { type Env } from '../config/env';
import { contractRef } from '../openapi/openapi';
import { DevUsersService } from './dev-users.service';

/** Lists the seeded users the web app can act as. Exists only with AUTH_MODE=dev. */
@ApiTags('dev')
@Controller('dev/users')
export class DevUsersController {
    private readonly enabled: boolean;

    constructor(
        private readonly devUsers: DevUsersService,
        config: ConfigService<Env, true>,
    ) {
        this.enabled = config.get('AUTH_MODE', { infer: true }) === 'dev';
    }

    @Get()
    @ApiOperation({ summary: 'Seeded users to act as (AUTH_MODE=dev, local only)' })
    @ApiOkResponse({ schema: { type: 'array', items: contractRef('DevUser') } })
    async list(): Promise<DevUser[]> {
        if (!this.enabled) throw new NotFoundException('Dev users exist only with AUTH_MODE=dev');
        return this.devUsers.list();
    }
}
