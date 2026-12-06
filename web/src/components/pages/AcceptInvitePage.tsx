import React, { useEffect, useId, useMemo, useState } from 'react';
import { AlertCircle, Check, Loader2, Users } from 'lucide-react';
import { Button } from '../common/Button';
import { BrandLogo } from '../common/BrandLogo';
import { LanguageSwitcher } from '../common/LanguageSwitcher';
import { FormAlert } from '../common/FormAlert';
import { authApi } from '../../lib/api/auth';
import type { AuthSession, InvitationPreview } from '../../lib/api/types';
import { OrdiumApiError } from '../../lib/api/client';
import { useLanguage } from '../../i18n/LanguageContext';

interface Props { token: string; onNavigate: (path: string) => void; onJoined: (session: AuthSession) => void; }

/** Public page behind the emailed link: shows who invited whom, then creates the member's account. */
export const AcceptInvitePage: React.FC<Props> = ({ token, onNavigate, onJoined }) => {
  const { t } = useLanguage();
  const ids = { first: useId(), last: useId(), password: useId(), confirm: useId() };
  const [preview, setPreview] = useState<InvitationPreview | null>(null);
  const [state, setState] = useState<'loading' | 'ready' | 'invalid'>(token ? 'loading' : 'invalid');
  const [firstName, setFirstName] = useState('');
  const [lastName, setLastName] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!token) return;
    let alive = true;
    authApi.lookupInvitation(token)
      .then(result => { if (alive) { setPreview(result); setState('ready'); } })
      .catch(() => { if (alive) setState('invalid'); });
    return () => { alive = false; };
  }, [token]);

  const rules = useMemo(() => [
    { id: 'length', ok: password.length >= 12, label: t('auth.rule_length', 'At least 12 characters') },
    { id: 'upper', ok: /[A-Z]/.test(password), label: t('auth.rule_upper', 'One uppercase letter') },
    { id: 'lower', ok: /[a-z]/.test(password), label: t('auth.rule_lower', 'One lowercase letter') },
    { id: 'digit', ok: /[0-9]/.test(password), label: t('auth.rule_digit', 'One number') },
  ], [password, t]);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setAttempt(n => n + 1);
    if (!firstName.trim() || !lastName.trim()) { setError(t('invite.err.name', 'أدخل اسمك ولقبك.')); return; }
    if (!rules.every(rule => rule.ok)) { setError(t('invite.err.password', 'كلمة المرور لا تستوفي الشروط أدناه.')); return; }
    if (password !== confirm) { setError(t('invite.err.confirm', 'كلمتا المرور غير متطابقتين.')); return; }
    setSubmitting(true); setError(null);
    try {
      const session = await authApi.acceptInvitation({ token, first_name: firstName.trim(), last_name: lastName.trim(), password });
      onJoined(session);
    } catch (e) {
      const message = e instanceof OrdiumApiError ? e.message : '';
      setError(message === 'email_has_account'
        ? t('invite.err.has_account', 'هذا البريد مسجّل بحساب آخر. سجّل الدخول به أو اطلب دعوة لبريد آخر.')
        : message === 'invalid_or_expired_invitation'
          ? t('invite.invalid', 'هذه الدعوة غير صالحة أو انتهت صلاحيتها. اطلب من صاحب المتجر إرسال دعوة جديدة.')
          : t('invite.err.generic', 'تعذر إنشاء الحساب الآن. حاول مرة أخرى.'));
    } finally { setSubmitting(false); }
  };

  const field = (id: string, label: string, value: string, set: (v: string) => void, type = 'text', autoComplete?: string) => (
    <div>
      <label htmlFor={id} className="block text-sm font-medium text-[#E2E8F0]">{label}</label>
      <input id={id} type={type} value={value} autoComplete={autoComplete} onChange={e => set(e.target.value)}
        className="mt-1.5 w-full min-h-[44px] rounded-xl border border-white/10 bg-white/[0.03] px-3 text-sm text-white focus:outline-none focus-visible:ring-2 focus-visible:ring-[#22D3EE]" />
    </div>
  );

  return (
    <div className="min-h-screen bg-[#080B12] text-white flex flex-col px-4 py-6 sm:py-8">
      <header className="max-w-5xl w-full mx-auto flex items-center justify-between gap-3">
        <BrandLogo onClick={() => onNavigate('/')} />
        <LanguageSwitcher variant="dropdown" align="end" />
      </header>
      <main className="flex-1 flex items-center justify-center py-10">
        <div className="ordium-auth-card w-full max-w-md p-8 space-y-5">
          {state === 'loading' && (
            <div role="status" className="flex items-center justify-center gap-2 text-sm text-[#A5B1C3]"><Loader2 className="w-4 h-4 animate-spin" />{t('invite.loading', 'جارٍ التحقق من الدعوة…')}</div>
          )}
          {state === 'invalid' && (
            <div className="text-center space-y-4">
              <AlertCircle className="w-10 h-10 mx-auto text-amber-300" />
              <h1 className="text-xl font-bold">{t('invite.invalid_title', 'الدعوة غير صالحة')}</h1>
              <p className="text-sm text-[#A5B1C3] leading-relaxed">{t('invite.invalid', 'هذه الدعوة غير صالحة أو انتهت صلاحيتها. اطلب من صاحب المتجر إرسال دعوة جديدة.')}</p>
              <Button variant="outline" onClick={() => onNavigate('/login')} className="min-h-[44px]">{t('invite.to_login', 'تسجيل الدخول')}</Button>
            </div>
          )}
          {state === 'ready' && preview && (
            <form onSubmit={submit} noValidate className="space-y-4">
              <div className="text-center space-y-2">
                <span className="inline-flex w-12 h-12 items-center justify-center rounded-2xl bg-[#22D3EE]/10 text-[#52D9E8]"><Users className="w-6 h-6" /></span>
                <h1 className="text-xl font-bold">{t('invite.title', 'انضم إلى فريق {org}').replace('{org}', preview.organization_name)}</h1>
                <p className="text-sm text-[#A5B1C3] leading-relaxed">
                  {(preview.invited_by
                    ? t('invite.subtitle_by', 'دعاك {name} بدور «{role}».').replace('{name}', preview.invited_by)
                    : t('invite.subtitle', 'دُعيت بدور «{role}».')).replace('{role}', t(`team.roles.${preview.role}`, preview.role))}
                </p>
                <p className="text-xs text-[#8A97AB]" dir="ltr">{preview.email}</p>
              </div>
              <div className="grid grid-cols-2 gap-3">
                {field(ids.first, t('auth.first_name_label', 'الاسم'), firstName, setFirstName, 'text', 'given-name')}
                {field(ids.last, t('auth.last_name_label', 'اللقب'), lastName, setLastName, 'text', 'family-name')}
              </div>
              {field(ids.password, t('auth.password_label', 'كلمة المرور'), password, setPassword, 'password', 'new-password')}
              <ul className="grid grid-cols-2 gap-1.5 text-xs" aria-live="polite">
                {rules.map(rule => (
                  <li key={rule.id} className={`flex items-center gap-1.5 ${rule.ok ? 'text-emerald-300' : 'text-[#8A97AB]'}`}><Check className="w-3.5 h-3.5" />{rule.label}</li>
                ))}
              </ul>
              {field(ids.confirm, t('auth.confirm_password_label', 'تأكيد كلمة المرور'), confirm, setConfirm, 'password', 'new-password')}
              <FormAlert message={error} focusKey={attempt} />
              <Button type="submit" className="w-full min-h-[44px] justify-center" isLoading={submitting} disabled={submitting}>{t('invite.submit', 'إنشاء حسابي والانضمام')}</Button>
              <p className="text-xs text-center text-[#8A97AB]">{t('invite.terms', 'بإنشاء الحساب فإنك توافق على شروط الخدمة وسياسة الخصوصية.')}</p>
            </form>
          )}
        </div>
      </main>
    </div>
  );
};
