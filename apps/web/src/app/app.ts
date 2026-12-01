import { ChangeDetectionStrategy, Component, inject } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { ElButton } from '@docqa/ui/button/button';
import { catchError, of } from 'rxjs';
import { ApiClient } from './core/api/api-client';
import { Auth } from './core/auth/auth';

@Component({
    imports: [ElButton, RouterOutlet, RouterLink, RouterLinkActive],
    selector: 'dq-root',
    templateUrl: './app.html',
    styleUrl: './app.scss',
    changeDetection: ChangeDetectionStrategy.OnPush,
})
export class App {
    private readonly auth = inject(Auth);
    protected readonly authEnabled = this.auth.enabled;
    protected readonly profile = this.auth.profile;

    protected signIn(): void {
        void this.auth.signIn(window.location.pathname);
    }

    protected signOut(): void {
        void this.auth.signOut();
    }

    protected readonly info = toSignal(
        inject(ApiClient)
            .info()
            .pipe(catchError(() => of(null))),
        {
            initialValue: null,
        },
    );
}
