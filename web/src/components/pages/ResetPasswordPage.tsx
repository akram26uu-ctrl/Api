import React, { useId, useState } from 'react';
import { AlertCircle, CheckCircle2, Eye, EyeOff, KeyRound, Lock } from 'lucide-react';
import { Button } from '../common/Button';
import { BrandLogo } from '../common/BrandLogo';
import { LanguageSwitcher } from '../common/LanguageSwitcher';
import { authApi } from '../../lib/api/auth';
import { OrdiumApiError } from '../../lib/api/client';
import { useLanguage } from '../../i18n/LanguageContext';

interface ResetPasswordPageProps { token: string; onNavigate: (path: string) => void; }

type Status = 'form' | 'saving' | 'done' | 'invalid';

const strongEnough = (value: string) => value.length >= 12 && /[A-Z]/.test(value) && /[a-z]/.test(value) && /\d/.test(value);

export const ResetPasswordPage: React.FC<ResetPasswordPageProps> = ({ token, onNavigate }) => {
  const { t } = useLanguage();
  const ids = useId();
  const passwordId = `${ids}-new`;
  const confirmId = `${ids}-confirm`;
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [show, setShow] = useState(false);
  const [status, setStatus] = useState<Status>(token ? 'form' : 'invalid');
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (status === 'saving') return;
    if (!strongEnough(password)) { setError(t('auth.reset.rules', 'At least 12 characters, with an uppercase letter, a lowercase letter and a number.')); return; }
    if (password !== confirm) { setError(t('auth.reset.mismatch', 'The two passwords do not match.')); return; }
    setStatus('saving');
    setError(null);
    try {
      await authApi.resetPassword(token, password);
      setStatus('done');
    } catch (err) {
      if (err instanceof OrdiumApiError && err.statusCode === 400) { setStatus('invalid'); return; }
      setStatus('form');
      setError(err instanceof OrdiumApiError && err.statusCode === 429
        ? t('auth.reset.too_many', 'Too many attempts. Wait a few minutes and try again.')
        : t('auth.reset.failed', 'The password could not be changed right now. Please try again.'));
    }
  };

  const title = status === 'done' ? t('auth.reset.done_title', 'Password changed')
    : status === 'invalid' ? t('auth.reset.invalid_title', 'Link expired')
      : t('auth.reset.new_title', 'Choose a new password');

  return (
    <div className="min-h-screen bg-[#080B12] text-white flex flex-col px-4 py-6 sm:py-8">
      <header className="max-w-5xl w-full mx-auto flex items-center justify-between gap-3">
        <BrandLogo onClick={() => onNavigate('/')} />
        <LanguageSwitcher variant="dropdown" align="end" />
      </header>
      <main className="flex-1 flex items-center justify-center py-10">
        <div className="ordium-auth-card w-full max-w-md p-8 text-center space-y-5">
          <div aria-hidden="true" className="mx-auto flex h-16 w-16 items-center justify-center rounded-2xl border border-white/10 bg-white/[0.03]">
            {status === 'done' && <CheckCircle2 className="w-8 h-8 text-[#48D6A0]" />}
            {status === 'invalid' && <AlertCircle className="w-8 h-8 text-[#FB7185]" />}
            {(status === 'form' || status === 'saving') && <KeyRound className="w-8 h-8 text-[#22D3EE]" />}
          </div>
          <p className="text-xs font-mono tracking-[0.2em] text-[#52D9E8]">{t('auth.verify_eyebrow', 'ORDIUM / ACCOUNT SECURITY')}</p>
          <h1 className="text-2xl font-bold">{title}</h1>
          {status === 'done' && (
            <>
              <p className="text-sm text-[#A5B1C3] leading-7" role="status" aria-live="polite">{t('auth.reset.done_body', 'Your new password is saved and every device was signed out. Sign in with the new password.')}</p>
              <Button variant="primary" className="w-full" onClick={() => onNavigate('/login')}>{t('nav.sign_in', 'Sign in')}</Button>
            </>
          )}
          {status === 'invalid' && (
            <>
              <p className="text-sm text-[#A5B1C3] leading-7" role="alert">{t('auth.reset.invalid_body', 'This reset link is invalid, expired or already used. Request a new one.')}</p>
              <Button variant="primary" className="w-full" onClick={() => onNavigate('/forgot-password')}>{t('auth.reset.request_new', 'Request a new link')}</Button>
            </>
          )}
          {(status === 'form' || status === 'saving') && (
            <form onSubmit={handleSubmit} noValidate className="space-y-4 text-start">
              <div>
                <label htmlFor={passwordId} className="ordium-label">{t('auth.reset.new_label', 'New password')}</label>
                <div className="relative" dir="ltr">
                  <span className="ordium-input-icon"><Lock aria-hidden="true" className="w-4 h-4" /></span>
                  <input id={passwordId} type={show ? 'text' : 'password'} autoComplete="new-password" value={password}
                    onChange={e => { setPassword(e.target.value); if (error) setError(null); }}
                    aria-describedby={`${passwordId}-hint`} className="ordium-input has-leading-icon pe-11" />
                  <button type="button" onClick={() => setShow(v => !v)} className="absolute inset-y-0 right-0 flex w-11 items-center justify-center text-[#A5B1C3] hover:text-white"
                    aria-label={show ? t('auth.hide_password', 'Hide password') : t('auth.show_password', 'Show password')}>
                    {show ? <EyeOff aria-hidden="true" className="w-4 h-4" /> : <Eye aria-hidden="true" className="w-4 h-4" />}
                  </button>
                </div>
                <p id={`${passwordId}-hint`} className="mt-1.5 text-xs text-[#8291A7] leading-5">{t('auth.reset.rules', 'At least 12 characters, with an uppercase letter, a lowercase letter and a number.')}</p>
              </div>
              <div>
                <label htmlFor={confirmId} className="ordium-label">{t('auth.reset.confirm_label', 'Confirm new password')}</label>
                <div className="relative" dir="ltr">
                  <span className="ordium-input-icon"><Lock aria-hidden="true" className="w-4 h-4" /></span>
                  <input id={confirmId} type={show ? 'text' : 'password'} autoComplete="new-password" value={confirm}
                    onChange={e => { setConfirm(e.target.value); if (error) setError(null); }} className="ordium-input has-leading-icon" />
                </div>
              </div>
              {error && <p role="alert" className="ordium-field-error">{error}</p>}
              <Button type="submit" variant="primary" className="w-full" isLoading={status === 'saving'}>{t('auth.reset.save_button', 'Save new password')}</Button>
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
