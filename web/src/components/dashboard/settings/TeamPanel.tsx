import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Check, Copy, Mail, RefreshCw, Send, Shield, Trash2, UserPlus, X } from 'lucide-react';
import { authApi } from '../../../lib/api/auth';
import type { TeamInvitation, TeamMember, TeamOverview } from '../../../lib/api/types';
import { ALL_PERMISSIONS, type Permission } from '../../../lib/permissions';
import { useLanguage } from '../../../i18n/LanguageContext';
import { Button } from '../../common/Button';
import { FormAlert } from '../../common/FormAlert';
import { LoadingState } from '../../common/EmptyState';

const ROLES = ['confirmation', 'shipping', 'viewer', 'admin', 'custom'] as const;
type AssignableRole = typeof ROLES[number];

/** Pick a preset role, then fine-tune individual permissions (the result becomes "custom" when it differs). */
const PermissionEditor: React.FC<{
  idPrefix: string;
  role: AssignableRole;
  permissions: string[];
  presets: Record<string, string[]>;
  grantable: string[];
  onChange: (role: AssignableRole, permissions: string[]) => void;
}> = ({ idPrefix, role, permissions, presets, grantable, onChange }) => {
  const { t } = useLanguage();
  const pickRole = (next: AssignableRole) => onChange(next, next === 'custom' ? permissions : (presets[next] ?? []).filter(p => grantable.includes(p)));
  const toggle = (permission: string) => {
    const next = permissions.includes(permission) ? permissions.filter(p => p !== permission) : [...permissions, permission];
    const ordered = ALL_PERMISSIONS.filter(p => next.includes(p));
    const preset = (Object.keys(presets) as AssignableRole[]).find(r => {
      const list = presets[r];
      return list.length === ordered.length && list.every(p => ordered.includes(p as Permission));
    });
    onChange(preset ?? 'custom', ordered);
  };
  return (
    <div className="space-y-4">
      <fieldset>
        <legend className="text-sm font-medium text-[var(--ordium-text)]">{t('team.role', 'الدور')}</legend>
        <div className="mt-2 flex flex-wrap gap-2">
          {ROLES.map(r => {
            const blocked = r !== 'custom' && (presets[r] ?? []).some(p => !grantable.includes(p));
            return (
              <button key={r} type="button" aria-pressed={role === r} disabled={blocked} onClick={() => pickRole(r)}
                className={`settings-chip min-h-[44px]${role === r ? ' settings-chip--on' : ''} disabled:opacity-40 disabled:cursor-not-allowed`}>
                {t(`team.roles.${r}`, r)}
              </button>
            );
          })}
        </div>
        <p className="mt-2 text-xs text-[var(--ordium-subtle)]">{t(`team.role_desc.${role}`, '')}</p>
      </fieldset>
      <fieldset>
        <legend className="text-sm font-medium text-[var(--ordium-text)]">{t('team.permissions', 'الصلاحيات')}</legend>
        <div className="mt-2 grid grid-cols-1 sm:grid-cols-2 gap-2">
          {ALL_PERMISSIONS.map(permission => {
            const id = `${idPrefix}-${permission}`;
            const allowed = grantable.includes(permission);
            return (
              <label key={permission} htmlFor={id} className={`min-h-[44px] flex items-start gap-2.5 rounded-xl border px-3 py-2.5 text-sm ${permissions.includes(permission) ? 'border-[var(--ordium-signal)]/40 bg-[var(--ordium-signal)]/5' : 'border-white/10'} ${allowed ? 'cursor-pointer' : 'opacity-40 cursor-not-allowed'}`}>
                <input id={id} type="checkbox" className="mt-1 accent-[var(--ordium-signal)]" disabled={!allowed}
                  checked={permissions.includes(permission)} onChange={() => toggle(permission)} />
                <span>
                  <span className="block text-[var(--ordium-text)]">{t(`team.perm.${permission}.title`, permission)}</span>
                  <span className="block text-xs text-[var(--ordium-subtle)] leading-relaxed">{t(`team.perm.${permission}.desc`, '')}</span>
                </span>
              </label>
            );
          })}
        </div>
      </fieldset>
    </div>
  );
};

export const TeamPanel: React.FC = () => {
  const { t, language } = useLanguage();
  const locale = language === 'ar' ? 'ar-DZ' : language === 'fr' ? 'fr-DZ' : 'en-GB';
  const [team, setTeam] = useState<TeamOverview | null>(null);
  const [loadError, setLoadError] = useState('');
  const [email, setEmail] = useState('');
  const [role, setRole] = useState<AssignableRole>('confirmation');
  const [permissions, setPermissions] = useState<string[]>(['orders.view', 'orders.confirm']);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [shareLink, setShareLink] = useState<{ email: string; url: string; emailed: boolean } | null>(null);
  const [copied, setCopied] = useState(false);
  const [editing, setEditing] = useState<{ id: string; role: AssignableRole; permissions: string[] } | null>(null);

  const load = useCallback(async () => {
    setLoadError('');
    try { setTeam(await authApi.getTeam()); }
    catch (e) { setLoadError(e instanceof Error ? e.message : t('team.load_error', 'تعذر تحميل الفريق.')); }
  }, [t]);
  useEffect(() => { void load(); }, [load]);

  const day = (iso?: string | null) => iso ? new Date(iso).toLocaleDateString(locale, { day: 'numeric', month: 'short', year: 'numeric' }) : '—';
  const known: Record<string, string> = useMemo(() => ({
    email_has_account: t('team.err.email_has_account', 'هذا البريد مسجّل بحساب Ordium آخر. ادعُ بريدًا آخر.'),
    no_permissions: t('team.err.no_permissions', 'اختر صلاحية واحدة على الأقل.'),
    owner_is_protected: t('team.err.owner', 'لا يمكن تعديل صاحب الحساب أو حذفه.'),
    cannot_change_yourself: t('team.err.self', 'لا يمكنك تعديل صلاحياتك أو حذف نفسك.'),
    member_outranks_you: t('team.err.outranks', 'لهذا العضو صلاحيات لا تملكها، فلا يمكنك تعديله.'),
    too_many_pending_invitations: t('team.err.too_many', 'لديك دعوات معلّقة كثيرة. ألغِ بعضها أولًا.'),
    invitation_revoked: t('team.err.revoked', 'هذه الدعوة أُلغيت.'),
    invitation_email_failed: t('team.err.email_failed', 'تعذر إرسال بريد الدعوة الآن. تأكد من العنوان وحاول مرة أخرى.'),
  }), [t]);
  const explain = (e: unknown) => {
    const message = e instanceof Error ? e.message : '';
    if (message.startsWith('cannot_grant')) return t('team.err.cannot_grant', 'لا يمكنك منح صلاحية لا تملكها.');
    return known[message] || message || t('team.err.generic', 'تعذر تنفيذ العملية.');
  };

  // Production sends the link by email only; test and local development also show it here.
  const announce = (inv: TeamInvitation) => {
    if (inv.invite_url) setShareLink({ email: inv.email, url: inv.invite_url, emailed: !!inv.emailed });
    else setNotice(t('team.sent_email_only', 'أُرسلت الدعوة إلى {email}. اطلب منه فتح الرابط في بريده (صالح 7 أيام).').replace('{email}', inv.email));
  };

  const invite = async (event: React.FormEvent) => {
    event.preventDefault();
    setError(null); setNotice(null); setShareLink(null);
    if (!/^\S+@\S+\.\S+$/.test(email.trim())) { setError(t('team.err.email', 'أدخل بريدًا إلكترونيًا صحيحًا.')); return; }
    if (permissions.length === 0) { setError(known.no_permissions); return; }
    setBusy('invite');
    try {
      const created = await authApi.inviteMember({ email: email.trim(), role, permissions });
      announce(created);
      setEmail('');
      await load();
    } catch (e) { setError(explain(e)); }
    finally { setBusy(null); }
  };

  const resend = async (inv: TeamInvitation) => {
    setBusy(`resend:${inv.id}`); setError(null); setNotice(null); setShareLink(null);
    try {
      const updated = await authApi.resendInvitation(inv.id);
      announce(updated);
      await load();
    } catch (e) { setError(explain(e)); }
    finally { setBusy(null); }
  };

  const revoke = async (inv: TeamInvitation) => {
    setBusy(`revoke:${inv.id}`); setError(null);
    try { await authApi.revokeInvitation(inv.id); await load(); }
    catch (e) { setError(explain(e)); }
    finally { setBusy(null); }
  };

  const saveMember = async () => {
    if (!editing) return;
    if (editing.permissions.length === 0) { setError(known.no_permissions); return; }
    setBusy(`save:${editing.id}`); setError(null);
    try {
      await authApi.updateMember(editing.id, { role: editing.role, permissions: editing.permissions });
      setEditing(null); setNotice(t('team.saved', 'تم حفظ الصلاحيات. تُطبَّق فورًا.'));
      await load();
    } catch (e) { setError(explain(e)); }
    finally { setBusy(null); }
  };

  const remove = async (member: TeamMember) => {
    const name = `${member.first_name} ${member.last_name}`.trim() || member.email;
    if (!window.confirm(t('team.remove_confirm', 'حذف {name} من الفريق؟ سيُسجَّل خروجه فورًا ويُحذف حسابه.').replace('{name}', name))) return;
    setBusy(`remove:${member.id}`); setError(null);
    try { await authApi.removeMember(member.id); setNotice(t('team.removed', 'تم حذف العضو.')); await load(); }
    catch (e) { setError(explain(e)); }
    finally { setBusy(null); }
  };

  const copy = async () => {
    if (!shareLink?.url) return;
    try { await navigator.clipboard.writeText(shareLink.url); setCopied(true); window.setTimeout(() => setCopied(false), 2000); } catch { /* ignore */ }
  };

  if (loadError) return (
    <div className="settings-card text-sm text-[var(--ordium-text)]">{loadError}
      <div><Button className="mt-3" variant="outline" size="sm" onClick={() => void load()} leftIcon={<RefreshCw className="w-3.5 h-3.5" />}>{t('common.retry', 'إعادة المحاولة')}</Button></div>
    </div>
  );
  if (!team) return <LoadingState message={t('team.loading', 'جارٍ تحميل الفريق…')} />;

  const roleLabel = (r: string) => r === 'owner' ? t('team.roles.owner', 'صاحب الحساب') : t(`team.roles.${r}`, r);

  return (
    <div className="space-y-6">
      <form onSubmit={invite} className="settings-card" noValidate>
        <div className="flex items-center gap-2"><UserPlus className="w-4 h-4 text-[var(--ordium-signal)]" /><h3 className="settings-card-title">{t('team.invite_title', 'دعوة عضو')}</h3></div>
        <p className="mt-1 text-xs text-[var(--ordium-subtle)]">{t('team.invite_desc', 'نرسل إليه بريدًا برابط لإنشاء حسابه. يرى ويفعل فقط ما تسمح به صلاحياته، ويمكنك تغييرها أو حذفه في أي وقت.')}</p>
        <label htmlFor="team-invite-email" className="mt-4 block text-sm font-medium text-[var(--ordium-text)]">{t('team.email', 'البريد الإلكتروني')}</label>
        <input id="team-invite-email" type="email" dir="ltr" autoComplete="off" value={email} onChange={e => setEmail(e.target.value)}
          placeholder="agent@example.com" className="settings-input mt-2 w-full sm:max-w-md" />
        <div className="mt-4">
          <PermissionEditor idPrefix="invite" role={role} permissions={permissions} presets={team.roles} grantable={team.grantable}
            onChange={(r, p) => { setRole(r); setPermissions(p); }} />
        </div>
        <div className="mt-4 flex flex-wrap items-center gap-3">
          <Button type="submit" isLoading={busy === 'invite'} disabled={busy !== null} leftIcon={<Send className="w-4 h-4" />} className="min-h-[44px]">{t('team.send_invite', 'إرسال الدعوة')}</Button>
        </div>
        {shareLink && (
          <div role="status" className="mt-4 rounded-xl border border-[var(--ordium-signal)]/20 bg-[var(--ordium-signal)]/5 p-3 text-sm">
            <p className="text-[var(--ordium-text)]">{shareLink.emailed
              ? t('team.sent', 'أُرسلت الدعوة إلى {email}. يمكنك أيضًا مشاركة الرابط مباشرة:').replace('{email}', shareLink.email)
              : t('team.not_emailed', 'تعذر إرسال البريد إلى {email}. شارك هذا الرابط معه:').replace('{email}', shareLink.email)}</p>
            <div className="mt-2 flex flex-col sm:flex-row gap-2">
              <input readOnly dir="ltr" value={shareLink.url} className="settings-input flex-1 text-xs" onFocus={e => e.currentTarget.select()} aria-label={t('team.link', 'رابط الدعوة')} />
              <Button type="button" variant="outline" size="sm" className="min-h-[44px]" onClick={() => void copy()} leftIcon={copied ? <Check className="w-4 h-4" /> : <Copy className="w-4 h-4" />}>{copied ? t('team.copied', 'نُسخ') : t('team.copy', 'نسخ الرابط')}</Button>
            </div>
            <p className="mt-2 text-xs text-[var(--ordium-subtle)]">{t('team.link_note', 'الرابط شخصي وصالح 7 أيام، ويُلغى عند إعادة الإرسال.')}</p>
          </div>
        )}
        <div className="mt-3"><FormAlert message={error} /></div>
        {notice && <p role="status" className="mt-2 text-sm text-emerald-300">{notice}</p>}
      </form>

      <section className="settings-card">
        <div className="flex items-center gap-2"><Shield className="w-4 h-4 text-[var(--ordium-signal)]" /><h3 className="settings-card-title">{t('team.members', 'أعضاء الفريق')} ({team.members.length})</h3></div>
        <ul className="mt-3 divide-y divide-white/5">
          {team.members.map(member => {
            const isEditing = editing?.id === member.id;
            return (
              <li key={member.id} className="py-3">
                <div className="flex flex-col sm:flex-row sm:items-center gap-3 justify-between">
                  <div className="min-w-0">
                    <p className="text-sm font-medium text-[var(--ordium-text)] truncate">
                      {`${member.first_name} ${member.last_name}`.trim()}{member.is_you && <span className="ms-2 text-xs text-[var(--ordium-subtle)]">({t('team.you', 'أنت')})</span>}
                    </p>
                    <p className="text-xs text-[var(--ordium-subtle)] truncate" dir="ltr">{member.email}</p>
                    <p className="mt-1 text-xs text-[var(--ordium-muted)]">
                      <span className="rounded-full border border-[var(--ordium-signal)]/20 bg-[var(--ordium-signal)]/5 px-2 py-0.5 text-[var(--ordium-signal)]">{roleLabel(member.role)}</span>
                      <span className="ms-2">{t('team.last_seen', 'آخر نشاط')}: {day(member.last_seen_at)}</span>
                    </p>
                  </div>
                  {!member.is_owner && !member.is_you && (
                    <div className="flex gap-2 shrink-0">
                      <Button type="button" variant="outline" size="sm" className="min-h-[44px]" disabled={busy !== null}
                        onClick={() => setEditing(isEditing ? null : { id: member.id, role: (ROLES as readonly string[]).includes(member.role) ? member.role as AssignableRole : 'custom', permissions: member.permissions })}>
                        {isEditing ? t('common.cancel', 'إلغاء') : t('team.edit', 'الصلاحيات')}
                      </Button>
                      <Button type="button" variant="danger" size="sm" className="min-h-[44px]" disabled={busy !== null} isLoading={busy === `remove:${member.id}`}
                        onClick={() => void remove(member)} leftIcon={<Trash2 className="w-3.5 h-3.5" />} aria-label={t('team.remove', 'حذف')}>
                        {t('team.remove', 'حذف')}
                      </Button>
                    </div>
                  )}
                </div>
                {!isEditing && !member.is_owner && (
                  <p className="mt-2 text-xs text-[var(--ordium-subtle)] leading-relaxed">{member.permissions.map(p => t(`team.perm.${p}.title`, p)).join(' · ')}</p>
                )}
                {isEditing && editing && (
                  <div className="mt-3 rounded-xl border border-white/10 p-3">
                    <PermissionEditor idPrefix={`edit-${member.id}`} role={editing.role} permissions={editing.permissions} presets={team.roles}
                      grantable={team.grantable} onChange={(r, p) => setEditing({ ...editing, role: r, permissions: p })} />
                    <Button type="button" className="mt-3 min-h-[44px]" isLoading={busy === `save:${member.id}`} disabled={busy !== null} onClick={() => void saveMember()}>{t('team.save', 'حفظ الصلاحيات')}</Button>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      </section>

      <section className="settings-card">
        <div className="flex items-center gap-2"><Mail className="w-4 h-4 text-[var(--ordium-signal)]" /><h3 className="settings-card-title">{t('team.invitations', 'دعوات بانتظار القبول')} ({team.invitations.length})</h3></div>
        {team.invitations.length === 0
          ? <p className="mt-3 text-xs text-[var(--ordium-subtle)]">{t('team.no_invitations', 'لا توجد دعوات معلّقة.')}</p>
          : (
            <ul className="mt-3 divide-y divide-white/5">
              {team.invitations.map(inv => (
                <li key={inv.id} className="py-3 flex flex-col sm:flex-row sm:items-center gap-3 justify-between">
                  <div className="min-w-0">
                    <p className="text-sm text-[var(--ordium-text)] truncate" dir="ltr">{inv.email}</p>
                    <p className="mt-1 text-xs text-[var(--ordium-muted)]">
                      {roleLabel(inv.role)} · {inv.status === 'expired'
                        ? <span className="text-amber-300">{t('team.expired', 'انتهت صلاحيتها')}</span>
                        : `${t('team.expires', 'تنتهي في')} ${day(inv.expires_at)}`}
                    </p>
                  </div>
                  <div className="flex gap-2 shrink-0">
                    <Button type="button" variant="outline" size="sm" className="min-h-[44px]" disabled={busy !== null} isLoading={busy === `resend:${inv.id}`}
                      onClick={() => void resend(inv)} leftIcon={<RefreshCw className="w-3.5 h-3.5" />}>{t('team.resend', 'إعادة الإرسال')}</Button>
                    <Button type="button" variant="ghost" size="sm" className="min-h-[44px]" disabled={busy !== null} isLoading={busy === `revoke:${inv.id}`}
                      onClick={() => void revoke(inv)} leftIcon={<X className="w-3.5 h-3.5" />}>{t('team.revoke', 'إلغاء الدعوة')}</Button>
                  </div>
                </li>
              ))}
            </ul>
          )}
      </section>
    </div>
  );
};
