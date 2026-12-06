import React, { useId, useState } from 'react';
import { KeyRound, Mail, MailCheck } from 'lucide-react';
import { Button } from '../common/Button';
import { BrandLogo } from '../common/BrandLogo';
import { LanguageSwitcher } from '../common/LanguageSwitcher';
import { authApi } from '../../lib/api/auth';
import { OrdiumApiError } from '../../lib/api/client';
import { useLanguage } from '../../i18n/LanguageContext';

interface ForgotPasswordPageProps { onNavigate: (path: string) => void; }

export const ForgotPasswordPage: React.FC<ForgotPasswordPageProps> = ({ onNavigate }) => {
  const { t } = useLanguage();
  const emailId = useId();
  const [email, setEmail] = useState('');
  const [sending, setSending] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (sending) return;
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim())) {
      setError(t('auth.errors.email_invalid', 'Please enter a valid work email address.'));
      return;
    }
    setSending(true);
    setError(null);
    try {
      await authApi.forgotPassword(email.trim());
      setSent(true);
    } catch (err) {
      setError(err instanceof OrdiumApiError && err.statusCode === 429
        ? t('auth.reset.too_many', 'Too many attempts. Wait a few minutes and try again.')
        : t('auth.resend_error', 'The message could not be sent right now. Please try again later.'));
    } finally {
      setSending(false);
    }
  };

  return (
    <div className="min-h-screen bg-[#080B12] text-white flex flex-col px-4 py-6 sm:py-8">
      <header className="max-w-5xl w-full mx-auto flex items-center justify-between gap-3">
        <BrandLogo onClick={() => onNavigate('/')} />
        <LanguageSwitcher variant="dropdown" align="end" />
      </header>
      <main className="flex-1 flex items-center justify-center py-10">
        <div className="ordium-auth-card w-full max-w-md p-8 text-center space-y-5">
          <div aria-hidden="true" className="mx-auto flex h-16 w-16 items-center justify-center rounded-2xl border border-white/10 bg-white/[0.03]">
            {sent ? <MailCheck className="w-8 h-8 text-[#48D6A0]" /> : <KeyRound className="w-8 h-8 text-[#22D3EE]" />}
          </div>
          <p className="text-xs font-mono tracking-[0.2em] text-[#52D9E8]">{t('auth.verify_eyebrow', 'ORDIUM / ACCOUNT SECURITY')}</p>
          <h1 className="text-2xl font-bold">{sent ? t('auth.reset.sent_title', 'Check your email') : t('auth.forgot_password_title', 'Password Reset')}</h1>
          {sent ? (
            <p className="text-sm text-[#A5B1C3] leading-7" role="status" aria-live="polite">
              {t('auth.reset.sent_body', 'If an account exists for this email, we sent a link to choose a new password. It is valid for 60 minutes. Check your spam folder too.')}
            </p>
          ) : (
            <form onSubmit={handleSubmit} noValidate className="space-y-4 text-start">
              <p className="text-sm text-[#A5B1C3] leading-7 text-center">{t('auth.reset.intro', 'Enter your account email and we will send you a link to choose a new password.')}</p>
              <div>
                <label htmlFor={emailId} className="ordium-label">{t('auth.email_label', 'Work email')}</label>
                <div className="relative" dir="ltr">
                  <span className="ordium-input-icon"><Mail aria-hidden="true" className="w-4 h-4" /></span>
                  <input id={emailId} type="email" inputMode="email" autoComplete="email" value={email}
                    onChange={e => { setEmail(e.target.value); if (error) setError(null); }}
                    placeholder={t('auth.email_placeholder', 'analyst@company.com')}
                    aria-invalid={error ? true : undefined} aria-describedby={error ? `${emailId}-error` : undefined}
                    className="ordium-input has-leading-icon font-mono" />
                </div>
                {error && <p id={`${emailId}-error`} role="alert" className="ordium-field-error">{error}</p>}
              </div>
              <Button type="submit" variant="primary" className="w-full" isLoading={sending}>
                {sending ? t('auth.resend_sending', 'Sending the link…') : t('auth.reset.send_button', 'Send reset link')}
              </Button>
            </form>
          )}
          <button type="button" onClick={() => onNavigate('/login')} className="min-h-10 text-sm text-[#52D9E8] hover:underline">
            {t('auth.back_to_login', 'Return to sign in')}
          </button>
        </div>
      </main>
    </div>
  );
};
