import { createParamDecorator, type ExecutionContext } from '@nestjs/common';
import { type Principal, type RequestWithPrincipal } from './principal';

/** The principal AuthGuard set on the request. Use only on guarded handlers. */
export const CurrentPrincipal = createParamDecorator(
    (_data: unknown, context: ExecutionContext): Principal => {
        const principal = context.switchToHttp().getRequest<RequestWithPrincipal>().principal;
        if (!principal) throw new Error('CurrentPrincipal used on a handler without AuthGuard');
        return principal;
    },
);
