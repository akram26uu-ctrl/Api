/**
 * "Continue with Google" for the sign-in and sign-up pages.
 *
 * Renders nothing until the account service confirms Google is configured, so the
 * button never appears on a deployment without GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET.
 * The server builds the authorization URL (state, nonce, PKCE) and keeps the secrets.
 */
import React, { useEffect, useState } from 'react';
import { Button } from './Button';
import { useLanguage } from '../../i18n/LanguageContext';
import { authApi } from '../../lib/api/auth';
import { OrdiumApiError } from '../../lib/api/client';

// Google's sign-in branding requires its standard "G" mark.
const GoogleMark: React.FC = () => (
  <svg aria-hidden="true" viewBox="0 0 48 48" className="w-[18px] h-[18px] shrink-0">
    <path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z" />
    <path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z" />
    <path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z" />
    <path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z" />
  </svg>
);

interface GoogleSignInProps {
  /** Placed under the button, e.g. the "or" divider before the email form. */
  divider?: boolean;
  onError?: (message: string) => void;
}

export const GoogleSignIn: React.FC<GoogleSignInProps> = ({ divider = true, onError }) => {
  const { t } = useLanguage();
  const [enabled, setEnabled] = useState(false);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    let active = true;
    void authApi.providers().then(p => { if (active) setEnabled(Boolean(p.google)); });
    return () => { active = false; };
  }, []);

  if (!enabled) return null;

  const start = async () => {
    setLoading(true);
    try {
      window.location.assign(await authApi.googleStart());
    } catch (err) {
      setLoading(false);
      onError?.(err instanceof OrdiumApiError && err.statusCode === 429
        ? t('auth.errors.rate_limited', 'Too many attempts. Please try again later.')
        : t('auth.google.start_failed', 'Google sign-in could not start. Please try again.'));
    }
  };

  return (
    <div className="space-y-5">
      <Button type="button" variant="outline" size="md" className="w-full justify-center" isLoading={loading}
        leftIcon={loading ? undefined : <GoogleMark />} onClick={() => void start()}>
        {t('auth.google.continue', 'Continue with Google')}
      </Button>
      {divider && (
        <div className="flex items-center gap-3 text-xs text-[var(--ordium-subtle)]" role="separator">
          <span className="h-px flex-1 bg-white/10" />
          <span>{t('auth.google.or', 'or with email')}</span>
          <span className="h-px flex-1 bg-white/10" />
        </div>
      )}
    </div>
  );
};

/** Localized text for the error codes the Google endpoints return. */
export function googleErrorMessage(err: unknown, t: (key: string, fallback: string) => string): string {
  const code = err instanceof OrdiumApiError ? err.message : '';
  const status = err instanceof OrdiumApiError ? err.statusCode : -1;
  switch (code) {
    case 'access_denied': return t('auth.google.cancelled', 'Google sign-in was cancelled.');
    case 'invalid_state': return t('auth.google.invalid_state', 'This sign-in attempt expired or was started in another browser. Please start again.');
    case 'google_email_unverified': return t('auth.google.email_unverified', 'Google has not verified the email address of this Google account.');
    case 'account_email_unverified': return t('auth.google.account_unverified', 'An ORDIUM account already uses this email but it is not verified yet. Confirm it from the email we sent you, then you can use Google.');
    case 'account_password_only': return t('auth.google.password_only', 'The email of this ORDIUM account was never verified, so it cannot be linked to Google. Sign in with your email and password.');
    case 'google_linked_elsewhere': return t('auth.google.linked_elsewhere', 'This ORDIUM account is already linked to a different Google account.');
    case 'account_inactive': return t('auth.errors.account_inactive', 'Your account is not active yet. Verify your email address first.');
    case 'google_unavailable': return t('auth.google.unavailable', 'Google cannot be reached right now. Please try again in a moment.');
    case 'signup_expired': return t('auth.google.signup_expired', 'Your Google sign-up session expired. Start again with Google.');
    case 'email_has_account': return t('auth.errors.conflict_email', 'An account with this email address already exists.');
    case 'google_rejected': return t('auth.google.rejected', 'Google sign-in could not be verified. Please try again.');
    default:
      if (status === 429) return t('auth.errors.rate_limited', 'Too many attempts. Please try again later.');
      if (status === 0) return t('auth.errors.network', 'Unable to reach ORDIUM. Check your connection and try again.');
      return t('auth.google.rejected', 'Google sign-in could not be verified. Please try again.');
  }
}
