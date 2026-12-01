import {
    type ApplicationConfig,
    inject,
    provideAppInitializer,
    provideBrowserGlobalErrorListeners,
} from '@angular/core';
import { provideHttpClient, withFetch, withInterceptors } from '@angular/common/http';
import { provideRouter, withComponentInputBinding } from '@angular/router';
import { ElThemeService, provideElTheme } from '@docqa/ui/theme/theme';
import { appRoutes } from './app.routes';
import { Auth } from './core/auth/auth';
import { ConfigService } from './core/config/app-config';
import { bearerInterceptor } from './core/http/bearer.interceptor';
import { devUserInterceptor } from './core/http/dev-user.interceptor';
import { requestIdInterceptor } from './core/http/request-id.interceptor';

export const appConfig: ApplicationConfig = {
    providers: [
        provideBrowserGlobalErrorListeners(),
        provideRouter(appRoutes, withComponentInputBinding()),
        provideHttpClient(
            withFetch(),
            withInterceptors([requestIdInterceptor, bearerInterceptor, devUserInterceptor]),
        ),
        provideElTheme({ mode: 'light' }),
        // Create the theme service at startup so it sets data-el-theme on <html>.
        provideAppInitializer(() => void inject(ElThemeService)),
        // Read /config.json and finish a Keycloak sign-in redirect before the first navigation.
        // inject() only works before the first await, so take both services first.
        provideAppInitializer(async () => {
            const configService = inject(ConfigService);
            const auth = inject(Auth);
            await auth.init(await configService.load());
        }),
    ],
};
