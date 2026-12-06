/**
 * Google redirects here after the merchant chooses an account. The code and state are
 * handed to the account service, which checks them against this browser's flow cookie,
 * then either signs in or asks a new merchant to complete the store form.
 */
import React, { useEffect, useRef, useState } from 'react';
import { AlertCircle, Loader2 } from 'lucide-react';
import { Button } from '../common/Button';
import { BrandLogo } from '../common/BrandLogo';
import { LanguageSwitcher } from '../common/LanguageSwitcher';
import { googleErrorMessage } from '../common/GoogleSignIn';
import { authApi } from '../../lib/api/auth';
import { AuthSession } from '../../lib/api/types';
import { OrdiumApiError } from '../../lib/api/client';
import { useLanguage } from '../../i18n/LanguageContext';

interface GoogleCallbackPageProps { onNavigate: (path: string) => void; onSignedIn: (session?: AuthSession) => void; }

export const GoogleCallbackPage: React.FC<GoogleCallbackPageProps> = ({ onNavigate, onSignedIn }) => {
  const { t } = useLanguage();
  const [error, setError] = useState<unknown>(null);
  const handled = useRef(false);

  useEffect(() => {
    // The flow cookie is single-use: never send the code twice (StrictMode re-runs effects).
    if (handled.current) return;
    handled.current = true;
    const params = new URLSearchParams(window.location.search);
    const code = params.get('code') || '';
    const state = params.get('state') || '';
    const googleError = params.get('error');
    // Keep the one-time code out of the address bar and history.
    try { window.history.replaceState(null, '', '/auth/google/callback'); } catch { /* ignore */ }
    if (googleError || !code || !state) {
      setError(new OrdiumApiError(400, 'GOOGLE', googleError === 'access_denied' ? 'access_denied' : 'google_rejected', ''));
      return;
    }
    authApi.googleCallback(code, state)
      .then(result => {
        if (result.status === 'signed_in') onSignedIn(result.session);
        else onNavigate('/register/google');
      })
      .catch(setError);
  }, [onNavigate, onSignedIn]);

  return (
    <div className="min-h-screen bg-[#080B12] text-white flex flex-col px-4 py-6 sm:py-8">
      <header className="max-w-5xl w-full mx-auto flex items-center justify-between gap-3">
        <BrandLogo onClick={() => onNavigate('/')} />
        <LanguageSwitcher variant="dropdown" align="end" />
      </header>
      <main className="flex-1 flex items-center justify-center py-10">
        <div className="ordium-auth-card w-full max-w-md p-8 text-center space-y-5">
          <div aria-hidden="true" className="mx-auto flex h-16 w-16 items-center justify-center rounded-2xl border border-white/10 bg-white/[0.03]">
            {error ? <AlertCircle className="w-8 h-8 text-[#FB7185]" /> : <Loader2 className="w-8 h-8 text-[#22D3EE] animate-spin" />}
          </div>
          <h1 className="text-2xl font-bold">
            {error ? t('auth.google.failed_title', 'Google sign-in failed') : t('auth.google.checking', 'Signing you in with Google…')}
          </h1>
          {error ? (
            <>
              <p role="alert" className="text-sm text-[#A5B1C3] leading-7">{googleErrorMessage(error, t)}</p>
              <div className="flex flex-col gap-3 pt-1">
                <Button variant="primary" className="w-full" onClick={() => onNavigate('/login')}>{t('auth.back_to_login', 'Return to sign in')}</Button>
                <button type="button" onClick={() => onNavigate('/register')} className="min-h-10 text-sm text-[#52D9E8] hover:underline">
                  {t('auth.create_account', 'Create account')}
                </button>
              </div>
            </>
          ) : (
            <p role="status" aria-live="polite" className="text-sm text-[#A5B1C3] leading-7">{t('auth.google.checking_desc', 'Checking your Google account securely.')}</p>
          )}
        </div>
      </main>
    </div>
  );
};
