/**
 * Confirmation call queue (D10–D13): summary line, four tabs, compact rows and
 * one "start calling" action that claims the next order and hands it to `onOpenOrder`.
 */
import React, { useCallback, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Phone, PhoneOff } from 'lucide-react';
import { Button } from '../../common/Button';
import { FormAlert } from '../../common/FormAlert';
import { ToastContainer, ToastMessage } from '../../common/Toast';
import { useLanguage } from '../../../i18n/LanguageContext';
import { usePermissions } from '../../../lib/permissions';
import { ordiumClient, OrdiumApiError } from '../../../lib/api/client';
import type { ConfirmationQueueItem, ConfirmationQueueScope } from '../../../lib/api/types';
import { resolveWilaya } from '../wilaya';
import { QueueTabs, QUEUE_PANEL_ID } from './QueueTabs';
import { useConfirmationQueue } from './useConfirmationQueue';
import { formatAgo, formatCallTime, formatDzd, formatIn, formatPhone } from './queueFormat';

type Tone = 'accent' | 'warning' | 'danger' | 'muted' | 'success';
type Translate = (key: string, fallback?: string) => string;

const TONE_TEXT: Record<Tone, string> = {
  accent: 'text-[var(--ordium-accent)]',
  warning: 'text-[var(--ordium-warning)]',
  danger: 'text-[var(--ordium-danger)]',
  success: 'text-[var(--ordium-success)]',
  muted: 'text-[var(--ordium-muted)]',
};
const TONE_PILL: Record<Tone, string> = {
  accent: 'bg-[var(--ordium-accent)]/12 text-[var(--ordium-accent)]',
  warning: 'bg-[var(--ordium-warning)]/12 text-[var(--ordium-warning)]',
  danger: 'bg-[var(--ordium-danger)]/12 text-[var(--ordium-danger)]',
  success: 'bg-[var(--ordium-success)]/12 text-[var(--ordium-success)]',
  muted: 'bg-white/5 text-[var(--ordium-muted)]',
};

const SCHEDULE_OUTCOMES = new Set(['callback', 'callback_requested', 'postponed']);
const fill = (text: string, values: Record<string, string | number>) =>
  Object.entries(values).reduce((acc, [key, value]) => acc.split(`{${key}}`).join(String(value)), text);

function riskOf(item: ConfirmationQueueItem, t: Translate): { label: string; tone: Tone } | null {
  if (item.decision === 'allow') return { label: t('dashboard.confirmation.queue.risk.allow', 'منخفض'), tone: 'success' };
  if (item.decision === 'review') return { label: t('dashboard.confirmation.queue.risk.review', 'مراجعة'), tone: 'warning' };
  if (item.decision === 'reject') return { label: t('dashboard.confirmation.queue.risk.reject', 'مرفوض'), tone: 'danger' };
  return null;
}

/** What the agent needs to know about the row, in one short phrase. */
function statusOf(item: ConfirmationQueueItem, scope: ConfirmationQueueScope, language: string, t: Translate, now: Date): { text: string; tone: Tone; callback: boolean } {
  if (item.claimed_by && !item.claimed_by_me) {
    return {
      text: item.claimed_by_name
        ? fill(t('dashboard.confirmation.queue.status.claimed_other', 'يعمل عليها: {name}'), { name: item.claimed_by_name })
        : t('dashboard.confirmation.queue.status.claimed_other_unknown', 'يعمل عليها عضو آخر'),
      tone: 'muted', callback: false,
    };
  }
  if (item.claimed_by_me) return { text: t('dashboard.confirmation.queue.status.claimed_me', 'محجوزة لك'), tone: 'accent', callback: false };
  const lastAt = item.last_attempt_at;
  if (scope === 'unreachable') {
    const base = t('dashboard.confirmation.queue.status.unreachable', 'تعذّر الوصول');
    return { text: lastAt ? `${base} · ${formatAgo(lastAt, language, now)}` : base, tone: 'danger', callback: false };
  }
  if (item.last_outcome === 'no_answer') {
    const base = t('dashboard.confirmation.queue.status.no_answer', 'لا يرد');
    if (scope === 'scheduled' && item.callback_at) {
      return { text: fill(t('dashboard.confirmation.queue.status.retry_at', 'لا يرد · إعادة {time}'), { time: formatCallTime(item.callback_at, language, t, now) }), tone: 'muted', callback: false };
    }
    return { text: lastAt ? `${base} · ${formatAgo(lastAt, language, now)}` : base, tone: 'muted', callback: false };
  }
  if (item.callback_at && item.last_outcome && SCHEDULE_OUTCOMES.has(item.last_outcome)) {
    const time = formatCallTime(item.callback_at, language, t, now);
    const key = item.last_outcome === 'postponed' ? 'postponed' : 'callback';
    const fallback = key === 'postponed' ? 'مؤجلة إلى {time}' : 'طلب الاتصال {time}';
    return { text: fill(t(`dashboard.confirmation.queue.status.${key}`, fallback), { time }), tone: 'warning', callback: true };
  }
  if (!item.attempt_count && !item.last_outcome) return { text: t('dashboard.confirmation.queue.status.new', 'جديدة'), tone: 'accent', callback: false };
  return { text: t(`dashboard.confirmation.outcome.${item.last_outcome}`, item.last_outcome || ''), tone: 'muted', callback: false };
}

/** Arabic counts take their own forms (طلبيتان، 3 طلبيات، 11 طلبية); French and English use one. */
function summaryKey(count: number, language: string): string {
  if (language !== 'ar') return 'summary_due';
  const category = new Intl.PluralRules('ar').select(count);
  return category === 'two' ? 'summary_due_two' : category === 'few' ? 'summary_due_few' : 'summary_due';
}

export interface OpenOrderOptions {
  /** This member now holds the order's claim (D12) and should release it when leaving without a result. */
  claimed?: boolean;
  /** When that claim ends (ISO), for the call screen's countdown. */
  claimedUntil?: string;
  /** No-answer attempts so far and the limit (from the claim, else the queue row). */
  attemptCount?: number;
  maxAttempts?: number;
  /** Someone else holds it, or the member cannot confirm: view only. */
  readOnly?: boolean;
  /** Shown inside the opened order, e.g. "يعمل عليها سارة الآن". */
  readOnlyReason?: string;
}

interface ConfirmationQueueProps {
  /** The single hand-over seam: claimed orders open the call screen, read-only ones the order drawer. */
  onOpenOrder: (orderId: string, options?: OpenOrderOptions) => Promise<void>;
  /** The call screen is open: stop polling (one refresh when it closes). */
  paused?: boolean;
  /** The merchant's attempt limit, loaded once by the page (null until known). */
  maxAttempts?: number | null;
}

export const ConfirmationQueue: React.FC<ConfirmationQueueProps> = ({ onOpenOrder, paused = false, maxAttempts = null }) => {
  const { t, language } = useLanguage();
  const access = usePermissions();
  const canConfirm = access.has('orders.confirm');
  const [scope, setScope] = useState<ConfirmationQueueScope>('all');
  const queue = useConfirmationQueue(scope, { paused, maxAttempts });
  const [busy, setBusyState] = useState<string | null>(null);
  // State updates land after the click: the ref also stops a double click in the same frame.
  const busyRef = useRef<string | null>(null);
  const setBusy = (value: string | null) => { busyRef.current = value; setBusyState(value); };
  const [toasts, setToasts] = useState<ToastMessage[]>([]);
  const now = new Date();

  const toast = useCallback((type: ToastMessage['type'], title: string, message?: string) => {
    const id = `${Date.now()}-${Math.random().toString(36).slice(2)}`;
    setToasts(prev => [...prev, { id, type, title, message }]);
    window.setTimeout(() => setToasts(prev => prev.filter(item => item.id !== id)), 6000);
  }, []);

  const refreshQueue = queue.refresh;
  /** For an order someone else holds, returns why it opens read-only; null for every other error (shown as a toast). */
  const claimError = useCallback((error: unknown): string | null => {
    void refreshQueue();
    if (error instanceof OrdiumApiError && error.code === 'claimed_by_other') {
      const name = typeof error.detail?.claimed_by_name === 'string' ? error.detail.claimed_by_name : '';
      return name
        ? fill(t('dashboard.confirmation.queue.claimed_other_toast', 'يعمل عليها {name} الآن'), { name })
        : t('dashboard.confirmation.queue.claimed_other_toast_unknown', 'يعمل عليها عضو آخر الآن');
    }
    if (error instanceof OrdiumApiError && error.code === 'already_resolved') {
      toast('info', t('dashboard.confirmation.queue.already_resolved', 'لم تعد هذه الطلبية بانتظار التأكيد'));
    } else {
      toast('error', t('dashboard.confirmation.queue.claim_error', 'تعذّر حجز الطلبية'), error instanceof Error ? error.message : undefined);
    }
    return null;
  }, [refreshQueue, t, toast]);

  const openRow = async (item: ConfirmationQueueItem) => {
    if (busyRef.current) return;
    setBusy(item.order_id);
    try {
      if (!canConfirm) { await onOpenOrder(item.order_id, { readOnly: true }); return; }
      let claimed = false;
      let claimedUntil: string | undefined;
      let attemptCount: number | undefined = item.attempt_count;
      let maxAttempts: number | undefined;
      let reason: string | null = null;
      try {
        const claim = await ordiumClient.claimOrder(item.order_id);
        claimedUntil = claim.claimed_until;
        attemptCount = claim.attempt_count ?? attemptCount;
        maxAttempts = claim.max_attempts;
        claimed = true;
      } catch (error) {
        reason = claimError(error);
        if (!reason) return;
      }
      // Wait for the order to open so a second click cannot claim another one meanwhile.
      await onOpenOrder(item.order_id, claimed ? { claimed: true, claimedUntil, attemptCount, maxAttempts } : { readOnly: true, readOnlyReason: reason ?? undefined });
    } finally {
      setBusy(null);
    }
  };

  const startCalling = async () => {
    if (!canConfirm || busyRef.current) return;
    setBusy('next');
    try {
      const claim = await ordiumClient.claimNext();
      if (claim) await onOpenOrder(claim.order_id, { claimed: true, claimedUntil: claim.claimed_until, attemptCount: claim.attempt_count, maxAttempts: claim.max_attempts });
      else {
        toast('info', t('dashboard.confirmation.queue.next_empty', 'لا طلبية للاتصال الآن'));
        void queue.refresh();
      }
    } catch (error) {
      const reason = claimError(error);
      if (reason) toast('info', reason);
    } finally {
      setBusy(null);
    }
  };

  const nextLabel = useMemo(() => {
    if (!queue.nextScheduledAt) return null;
    const soon = formatIn(queue.nextScheduledAt, language);
    return soon ?? formatCallTime(queue.nextScheduledAt, language, t);
  }, [queue.nextScheduledAt, language, t]);

  const due = queue.counts.due;
  const summary = [
    due === 0
      ? t('dashboard.confirmation.queue.summary_none', 'لا طلبيات تنتظر الاتصال الآن')
      : due === 1
        ? t('dashboard.confirmation.queue.summary_one', 'طلبية واحدة تنتظر اتصالك الآن')
        : fill(t(`dashboard.confirmation.queue.${summaryKey(due, language)}`, '{count} طلبية تنتظر اتصالك الآن'), { count: due }),
    nextLabel ? fill(t('dashboard.confirmation.queue.summary_next', 'أقرب موعد مجدول {when}'), { when: nextLabel }) : null,
  ].filter(Boolean).join(' · ');

  const emptyTitle = {
    all: t('dashboard.confirmation.queue.empty.all', 'لا طلبيات للاتصال الآن'),
    mine: t('dashboard.confirmation.queue.empty.mine', 'لا طلبيات مسندة لك الآن'),
    scheduled: t('dashboard.confirmation.queue.empty.scheduled', 'لا مواعيد اتصال مجدولة'),
    unreachable: t('dashboard.confirmation.queue.empty.unreachable', 'لا طلبيات في «تعذّر الوصول»'),
  }[scope];

  const errorMessage = queue.error
    ? `${t('dashboard.confirmation.queue.load_error', 'تعذّر تحميل طابور التأكيد')}${queue.error instanceof Error && queue.error.message ? ` — ${queue.error.message}` : ''}`
    : null;
  const showSkeleton = queue.loading && queue.items.length === 0 && !queue.error;

  return (
    <div className="space-y-5 sm:space-y-6">
      <section className="dashboard-page-heading">
        <div className="relative z-10 min-w-0">
          <h2>{t('dashboard.sidebar.confirmation_page', 'التأكيد')}</h2>
          <p className="mt-1 text-sm sm:text-[15px] text-[var(--ordium-muted)]" aria-live="polite">{summary}</p>
        </div>
        {canConfirm && (
          <div className="relative z-10 shrink-0 flex w-full sm:w-auto">
            <Button
              className="confirmation-btn w-full sm:w-auto"
              onClick={startCalling}
              isLoading={busy === 'next'}
              disabled={due === 0 && !queue.loading}
              leftIcon={<Phone className="w-[17px] h-[17px]" aria-hidden="true" />}
            >
              {t('dashboard.confirmation.queue.start', 'ابدأ الاتصال')}
            </Button>
          </div>
        )}
      </section>

      <QueueTabs active={scope} counts={queue.counts} onChange={setScope} />

      <div id={QUEUE_PANEL_ID} role="tabpanel" aria-labelledby={`confirmation-queue-tab-${scope}`} aria-busy={queue.loading} className="space-y-3">
        {errorMessage && queue.items.length === 0 && (
          <div className="space-y-3">
            <FormAlert message={errorMessage} requestId={queue.error instanceof OrdiumApiError ? queue.error.requestId : null} />
            <Button variant="ghost" onClick={() => { void queue.refresh(); }}>{t('dashboard.confirmation.queue.retry', 'إعادة المحاولة')}</Button>
          </div>
        )}

        {showSkeleton && (
          <div className="dashboard-panel overflow-hidden" aria-hidden="true">
            {[0, 1, 2, 3].map(index => (
              <div key={index} className="flex items-center justify-between gap-4 px-4 md:px-5 py-4 border-b border-[var(--desk-line)] last:border-b-0">
                <div className="space-y-2"><div className="h-3.5 w-36 rounded bg-white/[0.06] animate-pulse" /><div className="h-3 w-24 rounded bg-white/[0.04] animate-pulse" /></div>
                <div className="h-3.5 w-20 rounded bg-white/[0.06] animate-pulse" />
              </div>
            ))}
          </div>
        )}

        {!showSkeleton && !errorMessage && queue.items.length === 0 && (
          <div className="dashboard-panel flex flex-col items-center gap-2 px-6 py-10 text-center">
            <PhoneOff className="w-7 h-7 text-[var(--ordium-subtle)]" aria-hidden="true" />
            <p className="text-base font-semibold text-[var(--ordium-text)]">{emptyTitle}</p>
            <p className="text-sm text-[var(--ordium-muted)]">
              {queue.nextScheduledAt && scope !== 'unreachable'
                ? fill(t('dashboard.confirmation.queue.empty_next', 'أقرب موعد قادم: {when}'), { when: formatCallTime(queue.nextScheduledAt, language, t) })
                : t('dashboard.confirmation.queue.empty_hint', 'تظهر الطلبيات الجديدة هنا تلقائيًا.')}
            </p>
          </div>
        )}

        {queue.items.length > 0 && (
          <>
            {/* Phone: compact cards. */}
            <ul className="md:hidden flex flex-col gap-2.5" aria-label={t('dashboard.confirmation.queue.list_label', 'الطلبيات')}>
              {queue.items.map(item => {
                const status = statusOf(item, scope, language, t, now);
                const risk = riskOf(item, t);
                const wilaya = resolveWilaya(item.wilaya, language);
                const attempts = `${item.attempt_count}/${queue.maxAttempts}`;
                const body = (
                  <>
                    <span className="flex w-full items-baseline justify-between gap-3">
                      <span className="font-semibold text-[var(--ordium-text)] truncate">{item.customer_name}</span>
                      <span className="font-bold text-[var(--ordium-text)] whitespace-nowrap tabular-nums">{formatDzd(item.total_amount, language)}</span>
                    </span>
                    <span className="flex w-full items-baseline justify-between gap-3 text-[13px] text-[var(--ordium-muted)]">
                      <span className="truncate">{[wilaya, risk && item.decision !== 'allow' ? risk.label : null].filter(Boolean).join(' · ') || '—'}</span>
                      <span className={`whitespace-nowrap ${status.tone === 'muted' ? '' : TONE_TEXT[status.tone]}`}>
                        {status.text} · <span dir="ltr" className="tabular-nums">{attempts}</span>
                      </span>
                    </span>
                  </>
                );
                const cardClass = `flex w-full flex-col gap-1.5 rounded-[14px] border bg-[var(--ordium-surface)] px-4 py-3.5 text-start ${status.callback ? 'border-[var(--ordium-warning)]/30' : 'border-[var(--ordium-border)]'}`;
                return (
                  <li key={item.order_id}>
                    <button type="button" onClick={() => openRow(item)} disabled={busy !== null} aria-busy={busy === item.order_id}
                      className={`${cardClass} min-h-[44px] hover:bg-[var(--ordium-surface-raised)] disabled:cursor-wait focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]`}>
                      {body}
                    </button>
                  </li>
                );
              })}
            </ul>

            {/* Tablet and desktop: one row per order. */}
            <div className="hidden md:block dashboard-panel overflow-x-auto p-0">
              <div className="min-w-[760px]">
                <div className="confirmation-queue-grid px-5 py-3.5 text-[13px] text-[var(--ordium-subtle)] border-b border-[var(--desk-line)]" aria-hidden="true">
                  <span>{t('dashboard.confirmation.queue.col.customer', 'الزبون')}</span>
                  <span>{t('dashboard.confirmation.queue.col.wilaya', 'الولاية')}</span>
                  <span>{t('dashboard.confirmation.queue.col.amount', 'المبلغ')}</span>
                  <span>{t('dashboard.confirmation.queue.col.risk', 'الخطر')}</span>
                  <span>{t('dashboard.confirmation.queue.col.attempts', 'المحاولات')}</span>
                  <span>{t('dashboard.confirmation.queue.col.status', 'الحالة')}</span>
                </div>
                <ul aria-label={t('dashboard.confirmation.queue.list_label', 'الطلبيات')}>
                  {queue.items.map(item => {
                    const status = statusOf(item, scope, language, t, now);
                    const risk = riskOf(item, t);
                    const cells = (
                      <>
                        <span className="flex min-w-0 flex-col">
                          <span className="font-semibold text-[var(--ordium-text)] truncate">{item.customer_name}</span>
                          {item.phone && <span dir="ltr" className="self-start font-mono text-[13px] text-[var(--ordium-muted)]">{formatPhone(item.phone)}</span>}
                        </span>
                        <span className="text-[var(--ordium-muted)] truncate">{resolveWilaya(item.wilaya, language) || '—'}</span>
                        <span className="font-semibold text-[var(--ordium-text)] tabular-nums whitespace-nowrap">{formatDzd(item.total_amount, language)}</span>
                        <span>{risk ? <span className={`inline-block rounded-xl px-2.5 py-1 text-[13px] ${TONE_PILL[risk.tone]}`}>{risk.label}</span> : <span className="text-[var(--ordium-subtle)]">—</span>}</span>
                        <span dir="ltr" className="justify-self-start font-mono text-[var(--ordium-muted)]" aria-label={fill(t('dashboard.confirmation.queue.attempts_aria', '{count} من {max} محاولات'), { count: item.attempt_count, max: queue.maxAttempts })}>{item.attempt_count}/{queue.maxAttempts}</span>
                        <span className={`text-sm ${TONE_TEXT[status.tone]}`}>{status.text}</span>
                      </>
                    );
                    const rowClass = `confirmation-queue-grid w-full items-center px-5 py-4 text-start text-[15px] ${status.callback ? 'bg-[var(--ordium-warning)]/5' : ''}`;
                    return (
                      <li key={item.order_id} className="border-b border-[var(--desk-line)] last:border-b-0">
                        <button type="button" onClick={() => openRow(item)} disabled={busy !== null} aria-busy={busy === item.order_id}
                          className={`${rowClass} min-h-[44px] cursor-pointer hover:bg-[var(--desk-hover)] disabled:cursor-wait focus:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--ordium-signal)]`}>
                          {cells}
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </div>
            </div>
          </>
        )}

        {errorMessage && queue.items.length > 0 && (
          <p className="text-[13px] text-[var(--ordium-warning)]" role="status">{t('dashboard.confirmation.queue.refresh_error', 'تعذّر تحديث الطابور، تُعرض آخر نسخة محمّلة.')}</p>
        )}
        <p className="text-[13px] text-[var(--ordium-subtle)]">
          {canConfirm
            ? t('dashboard.confirmation.queue.hint', 'اضغط أي سطر لفتح الطلبية، أو «ابدأ الاتصال» ليختار Ordium الطلبية التالية ويحجزها لك 10 دقائق.')
            : t('dashboard.confirmation.queue.hint_viewer', 'تعرض لك هذه الصفحة الطابور للاطلاع فقط؛ الاتصال بالزبائن يحتاج صلاحية تأكيد الطلبات.')}
        </p>
      </div>

      {/* Above the order drawer (also z-50, portalled to body), so claim errors stay readable. */}
      {createPortal(
        <div className="relative z-[60]"><ToastContainer toasts={toasts} onDismiss={id => setToasts(prev => prev.filter(item => item.id !== id))} /></div>,
        document.body,
      )}
    </div>
  );
};
