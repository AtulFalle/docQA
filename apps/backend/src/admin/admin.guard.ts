import {
    type CanActivate,
    type ExecutionContext,
    ForbiddenException,
    Injectable,
} from '@nestjs/common';
import { type RequestWithPrincipal } from '../auth/principal';

/** Lets tenant admins through. Runs after AuthGuard, which sets the principal. */
@Injectable()
export class AdminGuard implements CanActivate {
    canActivate(context: ExecutionContext): boolean {
        const principal = context.switchToHttp().getRequest<RequestWithPrincipal>().principal;
        if (principal?.role !== 'admin') {
            throw new ForbiddenException('Only tenant admins can do this');
        }
        return true;
    }
}
