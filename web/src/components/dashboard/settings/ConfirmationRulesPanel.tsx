/**
 * «قواعد الاتصال»: how the call queue retries (D6–D9). Attempt limit, the wait between
 * «لا يرد» retries, the calling window (Algiers time) and what happens after the last attempt.
 */
import React, { useEffect, useState } from 'react';
import { ordiumClient } from '../../../lib/api/client';
import type { ConfirmationSettings } from '../../../lib/api/types';
import { useLanguage } from '../../../i18n/LanguageContext';
import { Feedback, LoadingCard, NumberField, SaveBar, isIntInRange } from './shippingSettingsShared';

type OnMax = 'unreachable' | 'cancel';
interface Rules { max_attempts: number; retry_interval_minutes: number; call_hours_start: string; call_hours_end: string; on_max_attempts: OnMax }

const HHMM = /^(?:[01]\d|2[0-3]):[0-5]\d$/;
const rulesOf = (s: ConfirmationSettings): Rules => ({
  max_attempts: s.max_attempts ?? 4,
  retry_interval_minutes: s.retry_interval_minutes ?? 120,
  call_hours_start: s.call_hours_start ?? '08:00',
  call_hours_end: s.call_hours_end ?? '21:00',
  on_max_attempts: s.on_max_attempts ?? 'unreachable',
});

export const ConfirmationRulesPanel: React.FC = () => {
  const { t, language } = useLanguage();
  const [settings, setSettings] = useState<ConfirmationSettings | null>(null);
  const [rules, setRules] = useState<Rules | null>(null);
  const [saved, setSaved] = useState<Rules | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [saving, setSaving] = useState(false);
  const [feedback, setFeedback] = useState<Feedback>(null);

  useEffect(() => {
    let active = true;
    ordiumClient.getConfirmationSettings()
      .then(value => { if (active) { setSettings(value); setRules(rulesOf(value)); setSaved(rulesOf(value)); } })
      .catch(() => { if (active) setLoadError(true); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, []);

  if (loading) return <LoadingCard />;
  if (loadError || !settings || !rules || !saved) return <p className="settings-feedback settings-feedback--error" role="alert">{t('settings.confirmation.load_error', 'تعذر تحميل إعدادات التأكيد. حدّث الصفحة للمحاولة مجددًا.')}</p>;

  const patch = (changes: Partial<Rules>) => { setRules(prev => prev ? { ...prev, ...changes } : prev); setFeedback(null); };
  const attemptsOk = isIntInRange(rules.max_attempts, 1, 10);
  const retryOk = isIntInRange(rules.retry_interval_minutes, 15, 1440);
  const startOk = HHMM.test(rules.call_hours_start);
  const endOk = HHMM.test(rules.call_hours_end);
  const windowOk = startOk && endOk && rules.call_hours_end > rules.call_hours_start;
  const invalid = !attemptsOk || !retryOk || !windowOk;
  const dirty = JSON.stringify(rules) !== JSON.stringify(saved);

  const save = async () => {
    if (invalid) return;
    setSaving(true); setFeedback(null);
    try {
      // The WhatsApp fields are required by the API; they are sent back unchanged.
      const result = await ordiumClient.updateConfirmationSettings({ whatsapp_enabled: settings.whatsapp_enabled, decisions: settings.decisions, auto_update_status: settings.auto_update_status, ...rules });
      setSettings(result); setRules(rulesOf(result)); setSaved(rulesOf(result));
      setFeedback({ kind: 'success', text: t('settings.call_rules.saved', 'تم حفظ قواعد الاتصال.') });
    } catch (error) {
      setFeedback({ kind: 'error', text: error instanceof Error && error.message ? error.message : t('settings.confirmation.save_error', 'لم تُحفظ الإعدادات. أعد المحاولة.') });
    } finally { setSaving(false); }
  };

  // Preview of the live values: «بعد 4 محاولات دون رد، تنتقل الطلبية إلى قائمة تعذّر الوصول».
  const category = attemptsOk ? new Intl.PluralRules(language).select(rules.max_attempts) : 'other';
  const afterKey = ['one', 'two', 'few'].includes(category) ? `settings.call_rules.preview_after_${category}` : 'settings.call_rules.preview_after';
  const after = t(afterKey, t('settings.call_rules.preview_after', 'بعد {n} محاولات دون رد،')).replace('{n}', String(rules.max_attempts));
  const then = rules.on_max_attempts === 'cancel'
    ? t('settings.call_rules.preview_cancel', 'تُلغى الطلبية تلقائيًا بسبب «تعذّر الوصول».')
    : t('settings.call_rules.preview_unreachable', 'تنتقل الطلبية إلى قائمة «تعذّر الوصول» وتقرّر أنت.');
  const retry = t('settings.call_rules.preview_retry', 'يُعاد الاتصال بمن لا يرد بعد {m} دقيقة، بين {start} و{end} بتوقيت الجزائر.')
    .replace('{m}', String(rules.retry_interval_minutes)).replace('{start}', rules.call_hours_start).replace('{end}', rules.call_hours_end);

  const timeField = (id: string, key: 'call_hours_start' | 'call_hours_end', label: string, ok: boolean) => (
    <div>
      <label htmlFor={id} className="settings-label mb-1.5">{label}</label>
      <input id={id} type="time" step={60} dir="ltr" className="settings-input w-32 tabular-nums" value={rules[key]} disabled={saving}
        onChange={event => patch({ [key]: event.target.value } as Partial<Rules>)}
        aria-invalid={!ok || (startOk && endOk && !windowOk)} aria-describedby="call-hours-help" />
    </div>
  );

  return (
    <div className="space-y-6">
      <div className="settings-card grid gap-5 sm:grid-cols-2">
        <NumberField id="call-max-attempts" label={t('settings.call_rules.max_attempts', 'عدد المحاولات قبل التوقف')} hint={t('settings.call_rules.max_attempts_hint', 'تُحتسب فقط مكالمات «لا يرد». بين 1 و10.')} min={1} max={10} value={rules.max_attempts} onChange={value => patch({ max_attempts: value })} disabled={saving} />
        <NumberField id="call-retry" label={t('settings.call_rules.retry', 'الانتظار قبل إعادة الاتصال')} hint={t('settings.call_rules.retry_hint', 'بعد «لا يرد» تعود الطلبية إلى الطابور بعد هذه المدة. بين 15 و1440 دقيقة.')} unit={t('settings.shipping.unit_minutes', 'دقيقة')} min={15} max={1440} value={rules.retry_interval_minutes} onChange={value => patch({ retry_interval_minutes: value })} disabled={saving} />
      </div>

      <fieldset className="settings-card" disabled={saving}>
        <legend className="settings-card-title mb-1">{t('settings.call_rules.hours', 'ساعات الاتصال (بتوقيت الجزائر)')}</legend>
        <p className="settings-hint mb-4">{t('settings.call_rules.hours_hint', 'أي موعد خارج هذه الساعات يُنقل إلى بداية الفترة التالية.')}</p>
        <div className="flex flex-wrap gap-5">
          {timeField('call-hours-start', 'call_hours_start', t('settings.call_rules.hours_start', 'من'), startOk)}
          {timeField('call-hours-end', 'call_hours_end', t('settings.call_rules.hours_end', 'إلى'), endOk)}
        </div>
        <p id="call-hours-help" className={windowOk ? 'sr-only' : 'settings-feedback settings-feedback--error mt-2'} role={windowOk ? undefined : 'alert'}>
          {windowOk ? '' : !startOk || !endOk ? t('settings.call_rules.hours_format', 'أدخل الوقت بصيغة HH:MM.') : t('settings.call_rules.hours_order', 'يجب أن تكون نهاية الفترة بعد بدايتها.')}
        </p>
      </fieldset>

      <fieldset className="settings-card space-y-1" disabled={saving}>
        <legend className="settings-card-title mb-3">{t('settings.call_rules.on_max', 'بعد آخر محاولة دون رد')}</legend>
        {([
          { value: 'unreachable', label: t('settings.call_rules.on_max_unreachable', 'انقلها إلى «تعذّر الوصول»'), hint: t('settings.call_rules.on_max_unreachable_hint', 'تخرج من الطابور وتقرّر أنت: اتصال أخير أو إلغاء. لا شيء يُلغى دون علمك.') },
          { value: 'cancel', label: t('settings.call_rules.on_max_cancel', 'ألغِها تلقائيًا'), hint: t('settings.call_rules.on_max_cancel_hint', 'تُلغى الطلبية بسبب «تعذّر الوصول» دون تدخّل منك.') },
        ] as { value: OnMax; label: string; hint: string }[]).map(option => (
          <label key={option.value} className="settings-check">
            <input type="radio" name="on-max-attempts" value={option.value} checked={rules.on_max_attempts === option.value} onChange={() => patch({ on_max_attempts: option.value })} />
            <span>
              <span className="block text-sm text-[var(--ordium-text)]">{option.label}</span>
              <span className="settings-hint">{option.hint}</span>
            </span>
          </label>
        ))}
      </fieldset>

      {!invalid && (
        <p className="settings-note" aria-live="polite" data-testid="call-rules-preview">{after} {then} {retry}</p>
      )}

      <SaveBar feedback={feedback} dirty={dirty} saving={saving} invalid={invalid} onSave={() => void save()} label={t('settings.call_rules.save', 'حفظ قواعد الاتصال')} />
    </div>
  );
};
