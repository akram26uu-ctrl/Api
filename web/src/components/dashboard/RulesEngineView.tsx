import React, { useEffect, useMemo, useState } from 'react';
import { PhoneListsPanel } from './PhoneListsPanel';
import { AlertTriangle, CheckCircle2, Gauge, RotateCcw, Save, ShieldCheck, SlidersHorizontal } from 'lucide-react';
import { Button } from '../common/Button';
import { useLanguage } from '../../i18n/LanguageContext';
import { ordiumClient } from '../../lib/api/client';
import { PageTabs, PageTabsBar } from './PageTabs';

type Profile = Record<string, any>;

const RULES = [
  ['high_cancel_rate_score', 'سجل الإلغاء المرتفع', 'التاريخ السابق للإلغاءات'],
  ['phone_reuse_score', 'إعادة استخدام الهاتف', 'تكرار الهاتف بين الطلبات'],
  ['device_reuse_score', 'إعادة استخدام الجهاز', 'تكرار بصمة الجهاز'],
  ['address_reuse_score', 'إعادة استخدام العنوان', 'تكرار عنوان الشحن'],
  ['multiple_customers_same_phone_score', 'عملاء متعددون / هاتف', 'أكثر من هوية مرتبطة بالهاتف'],
  ['multiple_phones_same_device_score', 'هواتف متعددة / جهاز', 'عدة هواتف على بصمة واحدة'],
  ['high_order_frequency_score', 'تسارع الطلبات', 'عدد مرتفع خلال نافذة زمنية قصيرة'],
  ['high_ip_frequency_score', 'تكرار عنوان IP', 'نشاط متكرر من نفس الشبكة'],
  ['multiple_customers_same_ip_score', 'عملاء متعددون / IP', 'عدة هويات من عنوان واحد'],
  ['new_device_score', 'جهاز جديد', 'جهاز جديد لدى عميل معروف'],
  ['vpn_score', 'إشارة VPN', 'شبكة VPN مكتشفة'],
  ['proxy_score', 'إشارة Proxy', 'Proxy مكتشف'],
  ['low_quality_identity_score', 'بيانات زبون غير جدية', 'اسم أو عنوان مثل test أو أحرف عشوائية'],
  ['suspicious_phone_score', 'رقم هاتف مريب', 'رقم ليس لمتعامل جوال أو أرقام مكررة'],
  ['address_location_mismatch_score', 'البلدية لا تتبع الولاية', 'البلدية المكتوبة تابعة لولاية أخرى'],
  ['remote_wilaya_score', 'ولاية بعيدة جدًا', 'توصيل إلى أقصى الجنوب مثل تمنراست أو جانت'],
  ['unverified_address_score', 'عنوان غير مؤكَّد', 'الولاية أو البلدية غير موجودة في القائمة الرسمية'],
  ['unanswered_confirmation_score', 'لا يرد على التأكيد', 'رقم تجاهل طلبات التأكيد أكثر من مرة'],
] as const;

export const RulesEngineView: React.FC = () => {
  const { t, isRTL } = useLanguage();
  const [profile, setProfile] = useState<Profile | null>(null);
  const [draft, setDraft] = useState<Profile | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const dirty = useMemo(() => JSON.stringify(profile) !== JSON.stringify(draft), [profile, draft]);

  const load = async () => {
    setLoading(true); setError(null); setSaved(false);
    try {
      const data = await ordiumClient.getRiskProfile();
      // An empty profile is a failed read, not twelve signals at zero.
      if (!data || typeof data.review_threshold !== 'number') {
        throw new Error(t('dashboard.rules.empty_profile', 'لم تصل إعدادات المخاطر من الخادم. أعد المحاولة بعد قليل.'));
      }
      setProfile(data); setDraft(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : t('dashboard.rules.load_error', 'تعذر تحميل ملف المخاطر.'));
    } finally { setLoading(false); }
  };

  useEffect(() => { void load(); }, []);

  const setValue = (key: string, value: number) => {
    setDraft(prev => prev ? { ...prev, [key]: Math.max(0, Math.min(100, Number.isFinite(value) ? value : 0)) } : prev);
    setSaved(false);
  };

  const save = async () => {
    if (!draft) return;
    setSaving(true); setError(null); setSaved(false);
    try {
      const payload = Object.fromEntries(
        Object.keys(draft)
          .filter(k => k.endsWith('_score') || k === 'review_threshold' || k === 'reject_threshold' || k === 'ai_review_mode')
          .map(k => [k, draft[k]])
      );
      const data = await ordiumClient.updateRiskProfile(payload);
      setProfile(data); setDraft(data); setSaved(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : t('dashboard.rules.save_error', 'تعذر حفظ الإعدادات.'));
    } finally { setSaving(false); }
  };

  const signalCount = RULES.length;
  const enabledSignals = RULES.filter(([key]) => Number(draft?.[key] ?? 0) > 0).length;
  const thresholdValid = draft ? Number(draft.review_threshold) < Number(draft.reject_threshold) : true;

  if (loading) return <div className="p-6 text-sm text-[var(--ordium-muted)]">{t('dashboard.rules.loading', 'جارٍ تحميل محرك القواعد…')}</div>;
  if (!draft) return <div className="p-6"><div className="rounded-2xl border border-red-500/20 bg-red-500/5 p-6 text-sm text-white"><p>{error || t('dashboard.rules.unavailable', 'ملف المخاطر غير متاح.')}</p><Button className="mt-4" variant="outline" size="sm" onClick={() => void load()}>{t('common.retry', 'إعادة المحاولة')}</Button></div></div>;

  return (
    <div className="dashboard-content space-y-6 sm:space-y-8" dir={isRTL ? 'rtl' : 'ltr'}>
      <section className="dashboard-hero relative">
        <div className="absolute -top-20 -end-10 h-44 w-44 rounded-full bg-cyan-500/10 blur-3xl" />
        <div className="relative flex flex-col xl:flex-row xl:items-center justify-between gap-5">
          <div className="flex items-start gap-4">
            <div className="w-11 h-11 rounded-xl bg-cyan-400/10 border border-cyan-400/20 flex items-center justify-center text-cyan-300 shrink-0"><SlidersHorizontal className="w-5 h-5" /></div>
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-lg font-bold text-white">{t('dashboard.rules.title', 'محرك القواعد')}</h2>
                <span className="rounded-full border border-[var(--ordium-signal)]/15 bg-[var(--ordium-signal)]/5 px-2.5 py-1 text-xs font-semibold text-[var(--ordium-signal)]">{signalCount} {t('dashboard.rules.signals', 'إشارات')}</span>
              </div>
              <p className="mt-1.5 text-xs text-[var(--ordium-muted)] max-w-2xl leading-relaxed">{t('dashboard.rules.subtitle', 'اضبط مساهمة إشارات المخاطر وعتبات القرار. التغييرات تحفظ على ملف حسابك وتدخل في التقييمات الجديدة فقط.')}</p>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {saved && <span className="inline-flex items-center gap-1.5 rounded-xl border border-emerald-400/15 bg-emerald-400/5 px-3 py-2 text-xs text-emerald-300"><CheckCircle2 className="w-3.5 h-3.5" />{t('dashboard.rules.saved', 'تم الحفظ')}</span>}
            {dirty && <span className="rounded-xl border border-amber-400/15 bg-amber-400/5 px-3 py-2 text-xs text-amber-300">{t('dashboard.rules.unsaved', 'تغييرات غير محفوظة')}</span>}
            <Button variant="outline" size="sm" disabled={!dirty || saving} onClick={() => setDraft(profile)} leftIcon={<RotateCcw className="w-3.5 h-3.5" />}>{t('dashboard.rules.reset', 'إعادة الضبط')}</Button>
            <Button variant="primary" size="sm" disabled={!dirty || saving || !thresholdValid} isLoading={saving} onClick={() => void save()} leftIcon={<Save className="w-3.5 h-3.5" />}>{t('dashboard.rules.save', 'حفظ التغييرات')}</Button>
          </div>
        </div>
      </section>

      {error && <div role="alert" className="rounded-xl border border-[var(--ordium-danger)]/20 bg-[var(--ordium-danger)]/5 px-4 py-3 text-sm text-[var(--ordium-danger)]">{error}</div>}

      <section className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div className="dashboard-panel p-5">
          <div className="flex items-center gap-2 text-[var(--ordium-signal)]"><Gauge className="w-4 h-4" aria-hidden="true" /><span className="text-xs font-semibold text-white">{t('dashboard.rules.decision_model', 'منطق القرار')}</span></div>
          {/* The two thresholds the whole dashboard colours scores by: editable here, saved with the weights. */}
          <div className="mt-4 grid grid-cols-2 gap-3">
            {([
              ['review_threshold', t('dashboard.rules.review_from', 'مراجعة ابتداءً من'), 0, 99, 'var(--ordium-warning)'],
              ['reject_threshold', t('dashboard.rules.reject_from', 'رفض ابتداءً من'), 1, 100, 'var(--ordium-danger)'],
            ] as const).map(([key, label, min, max, tone]) => (
              <label key={key} className="block">
                <span className="block text-xs font-semibold" style={{ color: tone }}>{label}</span>
                <input
                  type="number"
                  inputMode="numeric"
                  min={min}
                  max={max}
                  value={draft[key]}
                  onChange={e => setValue(key, Math.min(max, Math.max(min, Math.round(Number(e.target.value)))))}
                  aria-invalid={!thresholdValid}
                  className="mt-1.5 w-full min-h-11 rounded-xl border border-white/10 bg-[var(--ordium-canvas)] px-3 text-2xl font-bold text-white tabular-nums outline-none focus:border-[var(--ordium-signal)] aria-[invalid=true]:border-[var(--ordium-danger)]/60"
                  dir="ltr"
                />
              </label>
            ))}
          </div>
          <p className="mt-3 text-xs leading-relaxed text-[var(--ordium-subtle)]">
            {t('dashboard.rules.threshold_explain', 'الدرجة أقل من {review}: قبول. من {review} إلى {reject_minus}: مراجعة. {reject} فما فوق: رفض.')
              .replace(/\{review\}/g, String(draft.review_threshold))
              .replace('{reject_minus}', String(Math.max(Number(draft.review_threshold), Number(draft.reject_threshold) - 1)))
              .replace('{reject}', String(draft.reject_threshold))}
          </p>
          {!thresholdValid && <div className="mt-2 text-xs text-[var(--ordium-danger)] flex items-center gap-1.5" role="alert"><AlertTriangle className="w-3.5 h-3.5" aria-hidden="true" />{t('dashboard.rules.threshold_invalid_plain', 'يجب أن تكون عتبة المراجعة أقل من عتبة الرفض.')}</div>}
        </div>
        <div className="rounded-2xl border border-white/10 bg-[var(--ordium-surface)] p-5">
          <div className="flex items-center gap-2 text-emerald-300"><ShieldCheck className="w-4 h-4" /><span className="text-xs font-semibold text-white">{t('dashboard.rules.active_signals', 'الإشارات المفعلة')}</span></div>
          <div className="mt-3 text-3xl font-bold text-white">{enabledSignals}<span className="text-sm font-medium text-[var(--ordium-subtle)]"> / {signalCount}</span></div>
          <p className="mt-1 text-xs text-[var(--ordium-subtle)]">{t('dashboard.rules.zero_note', 'القيمة 0 تعطل مساهمة الإشارة.')}</p>
        </div>
        <div className="rounded-2xl border border-white/10 bg-[var(--ordium-surface)] p-5">
          <div className="text-xs font-semibold text-white">{t('dashboard.rules.max_score', 'الحد الأقصى للدرجة')}</div>
          <div className="mt-3 text-3xl font-bold text-[var(--ordium-signal)]">{draft.max_score}<span className="text-sm text-[var(--ordium-subtle)]"> / 100</span></div>
          <p className="mt-1 text-xs text-[var(--ordium-subtle)]">{t('dashboard.rules.max_score_note', 'يتم قص الدرجة النهائية عند هذا الحد.')}</p>
        </div>
      </section>

      <section className="dashboard-panel overflow-hidden">
        <div className="px-5 py-4 border-b border-white/5 flex items-center justify-between gap-4">
          <div><h3 className="text-sm font-semibold text-white">{t('dashboard.rules.signal_weights', 'أوزان إشارات المخاطر')}</h3><p className="mt-1 text-xs text-[var(--ordium-subtle)]">{t('dashboard.rules.signal_weights_desc', 'كل قيمة تمثل مقدار مساهمة الإشارة في درجة المخاطر عند تحققها.')}</p></div>
          <span className="hidden sm:inline text-xs text-[var(--ordium-subtle)] font-mono">0 — 100</span>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-px bg-white/5">
          {RULES.map(([key, fallbackLabel, fallbackDescription]) => {
            const label = t(`dashboard.rules.signal_labels.${key}.label`, fallbackLabel);
            const description = t(`dashboard.rules.signal_labels.${key}.description`, fallbackDescription);
            const value = Number(draft[key] ?? 0);
            return <div key={key} className="bg-[var(--ordium-surface-raised)]/65 p-4 sm:p-5 hover:bg-[#142033] transition-colors">
              <div className="flex items-start justify-between gap-3"><div><div className="text-xs font-semibold text-white">{label}</div><div className="mt-1 text-xs text-[var(--ordium-subtle)]">{description}</div></div><span className={`min-w-10 text-center rounded-lg border px-2 py-1 text-xs font-bold ${value === 0 ? 'border-white/10 text-[var(--ordium-subtle)]' : 'border-[var(--ordium-signal)]/15 bg-[var(--ordium-signal)]/5 text-[#67E8F9]'}`}>{value}</span></div>
              <div className="mt-4 flex items-center gap-3"><input aria-label={label} type="range" min={0} max={100} value={value} onChange={e => setValue(key, Number(e.target.value))} className="flex-1 accent-cyan-400" /><input aria-label={`${label} (${t('dashboard.rules.value', 'القيمة')})`} type="number" min={0} max={100} value={value} onChange={e => setValue(key, Number(e.target.value))} className="w-16 min-h-11 rounded-lg bg-[var(--ordium-canvas)] border border-white/[0.12] px-2 py-2 text-center text-sm text-white font-mono focus:outline-none focus:border-[var(--ordium-signal)] focus:ring-2 focus:ring-[var(--ordium-signal)]/15" /></div>
            </div>;
          })}
        </div>
      </section>

      {typeof draft.ai_review_mode === 'string' && (
        <section className="dashboard-panel p-5" aria-labelledby="ai-review-mode-title">
          <h3 id="ai-review-mode-title" className="text-sm font-semibold text-white">{t('dashboard.rules.ai_review.label', 'رأي الذكاء الاصطناعي')}</h3>
          <p className="mt-1 text-xs text-[var(--ordium-subtle)]">{t('dashboard.rules.ai_review.help', 'يراجع نموذج ذكاء اصطناعي الطلبات التي تحتاج إلى نظر ويقترح إجراءً مع الأسباب.')}</p>
          <div role="group" aria-labelledby="ai-review-mode-title" className="mt-3 inline-flex flex-wrap gap-2">
            {([
              ['off', t('dashboard.rules.ai_review.off', 'متوقف')],
              ['shadow', t('dashboard.rules.ai_review.shadow', 'استشاري (لا يغيّر القرار)')],
              ['active', t('dashboard.rules.ai_review.active', 'قرار نهائي')],
            ] as const).map(([mode, label]) => {
              const selected = draft.ai_review_mode === mode;
              return (
                <button
                  key={mode}
                  type="button"
                  aria-pressed={selected}
                  onClick={() => { setDraft(prev => prev ? { ...prev, ai_review_mode: mode } : prev); setSaved(false); }}
                  className={`min-h-11 rounded-xl border px-4 text-sm font-semibold transition-colors ${selected ? 'border-[var(--ordium-signal)] bg-[var(--ordium-signal)]/10 text-[var(--ordium-signal)]' : 'border-white/10 text-[var(--ordium-muted)] hover:text-white'}`}
                >{label}</button>
              );
            })}
          </div>
          <p className="mt-3 text-xs leading-relaxed text-[var(--ordium-subtle)]">
            {draft.ai_review_mode === 'active'
              ? t('dashboard.rules.ai_review.explain_active', 'رأيه هو القرار النهائي للطلبات التي يراجعها.')
              : draft.ai_review_mode === 'shadow'
                ? t('dashboard.rules.ai_review.explain_shadow', 'يظهر رأيه في تفاصيل الطلبية فقط، ولا يغيّر الدرجة ولا القرار.')
                : t('dashboard.rules.ai_review.explain_off', 'لا يُستعمل الذكاء الاصطناعي في تقييم الطلبات.')}
          </p>
        </section>
      )}

      <PhoneListsPanel />
    </div>
  );
};

export type RulesTab = 'rules' | 'test';

interface RulesPageProps {
  tab: RulesTab;
  /** Tabs this member may open, in order («القواعد» needs settings.manage, «جرّب» developers.manage). */
  tabs: RulesTab[];
  onTabChange: (tab: RulesTab) => void;
  /** Rendered for «جرّب» (the existing test-order simulator). */
  simulator: React.ReactNode;
}

/** «القواعد»: the risk rules and, beside them, «جرّب» to send a test order through them. */
export const RulesPage: React.FC<RulesPageProps> = ({ tab, tabs, onTabChange, simulator }) => {
  const { t } = useLanguage();
  const labels: Record<RulesTab, string> = { rules: t('dashboard.sidebar.rules_short', 'القواعد'), test: t('dashboard.rules.tab_test', 'جرّب') };
  return (
    <>
      {tabs.length > 1 && (
        <PageTabsBar>
          <PageTabs idPrefix="rules" label={t('dashboard.sidebar.rules', 'قواعد المخاطر')} active={tab} onChange={onTabChange} tabs={tabs.map(id => ({ id, label: labels[id] }))} />
        </PageTabsBar>
      )}
      <div role={tabs.length > 1 ? 'tabpanel' : undefined} id="rules-panel" aria-labelledby={tabs.length > 1 ? `rules-tab-${tab}` : undefined}>
        {tab === 'test' ? simulator : <RulesEngineView />}
      </div>
    </>
  );
};
