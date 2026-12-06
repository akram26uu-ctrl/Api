/**
 * The call screen (Task 7): one claimed order at a time. Full screen on the phone,
 * two columns on wider screens. A result waits 5 seconds (undo) before it is sent;
 * once saved, the parent moves on to the next order (`POST /confirmation/queue/next`).
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ChevronRight, Clock, MessageCircle, Phone, Undo2 } from 'lucide-react';
import { useLanguage } from '../../../i18n/LanguageContext';
import { ordiumClient, OrdiumApiError } from '../../../lib/api/client';
import type { Order, OrderConfirmationAttempt } from '../../../lib/api/types';
import { riskSignalLabel } from '../../../lib/riskSignals';
import { callUrl as buildCallUrl, whatsappUrl as buildWhatsappUrl } from '../../../lib/contact';
import { CONFIRMATION_TEMPLATES, getDefaultTemplateId, renderTemplate } from '../../../lib/confirmationTemplates';
import { useConfirmationLabel } from '../ConfirmationChip';
import { OutcomeBar, type MainOutcome, type MoreOutcome } from './OutcomeBar';
import { focusEditActions, LEAVE_CONFIRM_MS, OrderEditForm } from './OrderEditForm';
import { CancelReasonSheet, useCancelReasonLabel, type CancelReason } from './CancelReasonSheet';
import { CallbackPicker, type CallHours } from './CallbackPicker';
import { formatCallTime, formatPhone } from './queueFormat';
import { nextCallWindow, toAlgiersIso } from './callTime';

/** Same undo window as the order drawer. */
export const UNDO_WINDOW_MS = 5000;
const CLAIM_TTL_MS = 10 * 60_000;
// The order drawer's preference: single-key shortcuts can be switched off (WCAG 2.1.4).
const SHORTCUTS_STORAGE_KEY = 'ordium_order_shortcuts_enabled';
const MERCHANT_LIST_SIGNALS = new Set(['phone_blocklisted', 'phone_trustlisted']);
const AI_REVIEW_EVENT = 'ai_review';

type Outcome = OrderConfirmationAttempt['outcome'];
type Channel = 'whatsapp' | 'manual_call';
interface AttemptPayload {
  channel: Channel;
  outcome: Outcome;
  notes?: string;
  reason_code?: string;
  callback_at?: string;
  handle_seconds?: number;
}
interface PendingResult { payload: AttemptPayload; label: string; timer: number }

export type CallFinish =
  | { kind: 'saved'; outcome: Outcome }
  | { kind: 'skip' }
  /** The order was taken or settled elsewhere: say why, then move on. */
  | { kind: 'conflict'; message: string };

export interface CallNotice { tone: 'info' | 'warning'; text: string }

interface CallScreenProps {
  order: Order;
  /** When this member's claim ends (D12); renewed on every save. */
  claimedUntil: string | null;
  storeName?: string;
  /** No-answer attempts so far (server `attempt_count`) and the limit; null until known. */
  attemptCount: number | null;
  maxAttempts: number | null;
  callHours: CallHours;
  /** Moving to the next order. */
  busy?: boolean;
  notice?: CallNotice | null;
  /** Back to the queue. `saved` = a result was just recorded, so the claim is already free. */
  onBack: (saved?: boolean) => void;
  onFinished: (result: CallFinish) => void;
}

const fill = (text: string, values: Record<string, string | number>) =>
  Object.entries(values).reduce((acc, [key, value]) => acc.split(`{${key}}`).join(String(value)), text);
const isTyping = (target: EventTarget | null) => {
  const el = target as HTMLElement | null;
  return Boolean(el && (el.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName)));
};
const PHONE_QUERY = '(max-width: 767.98px)';

/** Phone width: the screen is a full-screen modal layer there (CSS does the layout; no remount). */
function usePhoneLayer(): boolean {
  const [phone, setPhone] = useState(() => typeof window !== 'undefined' && window.matchMedia(PHONE_QUERY).matches);
  useEffect(() => {
    const query = window.matchMedia(PHONE_QUERY);
    const onChange = () => setPhone(query.matches);
    query.addEventListener('change', onChange);
    return () => query.removeEventListener('change', onChange);
  }, []);
  return phone;
}

/** Makes everything outside `layer` inert (siblings along its ancestor path); returns the undo. */
function inertOutside(layer: HTMLElement): () => void {
  const changed: HTMLElement[] = [];
  for (let node: HTMLElement | null = layer; node && node !== document.body; node = node.parentElement) {
    const parent = node.parentElement;
    if (!parent) break;
    for (const sibling of Array.from(parent.children) as HTMLElement[]) {
      if (sibling === node || sibling.inert || sibling.tagName === 'SCRIPT') continue;
      sibling.inert = true;
      changed.push(sibling);
    }
  }
  return () => changed.forEach(element => { element.inert = false; });
}


export const CallScreen: React.FC<CallScreenProps> = ({ order: claimedOrder, claimedUntil, storeName, attemptCount, maxAttempts, callHours, busy = false, notice, onBack, onFinished }) => {
  const { t, language } = useLanguage();
  const outcomeLabel = useConfirmationLabel();
  const reasonLabel = useCancelReasonLabel();
  const openedAt = useRef(Date.now());
  // Saves go to the store/environment this screen was opened in, even if the header switches
  // meanwhile (a result in its undo window is flushed when the view unmounts).
  const requestScope = useRef(ordiumClient.requestScope());
  const channel = useRef<Channel>('manual_call');
  const mounted = useRef(true);
  const callLink = useRef<HTMLAnchorElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const layer = useRef<HTMLDivElement>(null);
  const phoneLayer = usePhoneLayer();
  // The order as last saved here (Task 8 edits); the delta is measured against the total at opening.
  const [order, setOrder] = useState<Order>(claimedOrder);
  const baseTotal = useRef(claimedOrder.amount);
  const [editVersion, setEditVersion] = useState(0);
  const [savedFlags, setSavedFlags] = useState<string[] | null>(null);
  const [editDirty, setEditDirty] = useState(false);
  const editDirtyRef = useRef(false);
  editDirtyRef.current = editDirty;

  const [attempts, setAttempts] = useState<OrderConfirmationAttempt[] | null>(null);
  const [attemptsError, setAttemptsError] = useState(false);
  const [note, setNote] = useState('');
  const [sheet, setSheet] = useState<'cancel' | 'callback' | 'postponed' | null>(null);
  const [pending, setPendingState] = useState<PendingResult | null>(null);
  const pendingRef = useRef<PendingResult | null>(null);
  const setPending = (value: PendingResult | null) => { pendingRef.current = value; setPendingState(value); };
  const [saving, setSaving] = useState(false);
  const savingRef = useRef(false);
  const [error, setError] = useState<string | null>(null);
  const [until, setUntil] = useState<number | null>(() => (claimedUntil ? new Date(claimedUntil).getTime() : null));
  const [now, setNow] = useState(() => Date.now());
  const [shortcutsEnabled] = useState<boolean>(() => { try { return localStorage.getItem(SHORTCUTS_STORAGE_KEY) !== 'false'; } catch { return true; } });
  const finishedRef = useRef(onFinished);
  finishedRef.current = onFinished;

  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => { heading.current?.focus({ preventScroll: true }); }, []);
  // On a phone the screen covers the app: the rest of the page is inert while it is open.
  useEffect(() => (phoneLayer && layer.current ? inertOutside(layer.current) : undefined), [phoneLayer]);

  useEffect(() => {
    let active = true;
    ordiumClient.getConfirmationAttempts(order.id)
      .then(result => { if (active) setAttempts(result.data || []); })
      .catch(() => { if (active) setAttemptsError(true); });
    return () => { active = false; };
  }, [order.id]);

  // The claim countdown ticks once a second while a claim end is known.
  useEffect(() => {
    if (until === null) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [until]);

  /** 409/422 from the queue rules → a message and the next order; null for other errors. */
  const conflictMessage = useCallback((err: unknown): string | null => {
    if (!(err instanceof OrdiumApiError)) return null;
    if (err.code === 'claimed_by_other') {
      const name = typeof err.detail?.claimed_by_name === 'string' ? err.detail.claimed_by_name : '';
      return name
        ? fill(t('dashboard.confirmation.screen.taken_by', 'أخذ {name} هذه الطلبية.'), { name })
        : t('dashboard.confirmation.screen.taken_by_unknown', 'أخذ عضو آخر هذه الطلبية.');
    }
    if (err.code === 'already_resolved') {
      return fill(t('dashboard.confirmation.screen.already_resolved', 'الطلبية {order} لم تعد بانتظار التأكيد (ربما ردّ الزبون عبر واتساب).'), { order: order.order_number });
    }
    return null;
  }, [order.order_number, t]);

  /** Sends a result. `then` decides what happens after a successful save. */
  const commit = useCallback(async (payload: AttemptPayload, then: 'next' | 'back' | 'none', keepalive = false) => {
    if (savingRef.current) return;
    savingRef.current = true;
    setSaving(true);
    setError(null);
    try {
      await ordiumClient.recordConfirmationAttempt(order.id, payload, { workspace: true, keepalive, scope: requestScope.current });
      if (!mounted.current) return;
      if (then === 'next') finishedRef.current({ kind: 'saved', outcome: payload.outcome });
      else if (then === 'back') onBack(true);
    } catch (err) {
      if (!mounted.current) return;
      const conflict = conflictMessage(err);
      if (conflict) { finishedRef.current({ kind: 'conflict', message: conflict }); return; }
      if (err instanceof OrdiumApiError && err.code === 'reason_required') {
        setNote(payload.notes || '');
        setSheet('cancel');
        return;
      }
      setNote(payload.notes || '');
      setError(`${t('dashboard.confirmation.save_error', 'تعذر حفظ نتيجة التأكيد')}${err instanceof Error && err.message ? ` — ${err.message}` : ''}`);
    } finally {
      savingRef.current = false;
      if (mounted.current) setSaving(false);
    }
  }, [conflictMessage, onBack, order.id, t]);
  const commitRef = useRef(commit);
  commitRef.current = commit;

  /** Sends the waiting result now (leaving, or "next" pressed during the undo window). */
  const flush = useCallback((then: 'next' | 'back' | 'none', keepalive = false) => {
    const waiting = pendingRef.current;
    if (!waiting) return false;
    window.clearTimeout(waiting.timer);
    setPending(null);
    void commitRef.current(waiting.payload, then, keepalive);
    return true;
  }, []);

  // Leaving the page or the screen with a result in its undo window saves it at once,
  // as the drawer does. A page kept in the back/forward cache keeps its timer instead.
  useEffect(() => {
    const onPageHide = (event: PageTransitionEvent) => { if (!event.persisted) flush('none', true); };
    window.addEventListener('pagehide', onPageHide);
    return () => { window.removeEventListener('pagehide', onPageHide); flush('none', true); };
  }, [flush]);

  const choose = (outcome: Outcome, extra: { reason?: CancelReason; at?: Date } = {}) => {
    if (pendingRef.current || savingRef.current || busy || editDirty) return;
    if (outcome === 'cancelled' && !extra.reason) { setSheet('cancel'); return; }
    setSheet(null);
    setError(null);
    const payload: AttemptPayload = {
      channel: channel.current,
      outcome,
      notes: note.trim() || undefined,
      reason_code: extra.reason,
      callback_at: extra.at ? toAlgiersIso(extra.at) : undefined,
      handle_seconds: Math.max(0, Math.round((Date.now() - openedAt.current) / 1000)),
    };
    let label = outcomeLabel(outcome);
    if (extra.reason) label = `${label} · ${reasonLabel(extra.reason)}`;
    // What the server will store: a time outside call hours moves to the next window (D8).
    if (extra.at) label = `${label} · ${formatCallTime(nextCallWindow(extra.at, callHours.start, callHours.end).toISOString(), language, t)}`;
    const timer = window.setTimeout(() => {
      if (pendingRef.current?.timer !== timer) return;
      setPending(null);
      void commitRef.current(payload, 'next');
    }, UNDO_WINDOW_MS);
    setPending({ payload, label, timer });
    setNote('');
  };

  const undo = () => {
    const waiting = pendingRef.current;
    if (!waiting) return;
    window.clearTimeout(waiting.timer);
    setPending(null);
    setNote(waiting.payload.notes || '');
  };

  // An unsaved order edit: the first Esc / N / back only warns (and focuses save); the same
  // action again within LEAVE_CONFIRM_MS leaves and drops the edit.
  const leaveArm = useRef<{ action: string; at: number } | null>(null);
  const [leaveWarn, setLeaveWarn] = useState(false);
  const mayLeave = (action: string) => {
    if (!editDirtyRef.current) return true;
    const armed = leaveArm.current;
    if (armed && armed.action === action && Date.now() - armed.at <= LEAVE_CONFIRM_MS) {
      leaveArm.current = null;
      setLeaveWarn(false);
      return true;
    }
    leaveArm.current = { action, at: Date.now() };
    setLeaveWarn(true);
    focusEditActions(layer.current);
    return false;
  };
  useEffect(() => {
    if (!leaveWarn) return;
    const timer = window.setTimeout(() => setLeaveWarn(false), LEAVE_CONFIRM_MS);
    return () => window.clearTimeout(timer);
  }, [leaveWarn]);

  const back = () => {
    if (!mayLeave('back')) return;
    if (flush('back')) return;
    if (!savingRef.current) onBack();
  };
  const next = () => {
    if (!mayLeave('next')) return;
    if (flush('next')) return;
    if (!savingRef.current && !busy) finishedRef.current({ kind: 'skip' });
  };

  // Pressing call or WhatsApp records that contact started (as the drawer does) and renews the claim.
  const contactStarted = (used: Channel) => {
    channel.current = used;
    ordiumClient.recordConfirmationAttempt(order.id, { channel: used, outcome: 'contact_started' }, { workspace: true, scope: requestScope.current })
      .then(() => { if (mounted.current) setUntil(Date.now() + CLAIM_TTL_MS); })
      .catch(err => {
        if (!mounted.current) return;
        const conflict = conflictMessage(err);
        if (conflict) finishedRef.current({ kind: 'conflict', message: conflict });
      });
  };

  const onMore = (outcome: MoreOutcome) => {
    if (outcome === 'callback' || outcome === 'postponed') { setSheet(outcome); return; }
    choose(outcome);
  };

  // Keyboard: 1 confirmed, 2 no answer, 3 cancelled, C call, N next, Esc back to the queue.
  // Only while this screen is open, never while typing, a sheet is open or a menu has focus.
  const keyHandler = useRef<(event: KeyboardEvent) => void>(() => undefined);
  keyHandler.current = (event: KeyboardEvent) => {
    if (!shortcutsEnabled || event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || event.repeat) return;
    if (sheet || isTyping(event.target)) return;
    const inside = (event.target as HTMLElement | null)?.closest?.('[role="menu"],[role="dialog"]');
    if (inside && inside !== layer.current) return;
    const code = event.code;
    let handled = true;
    if (code === 'Escape') back();
    else if (code === 'KeyN') next();
    else if (pendingRef.current || savingRef.current || busy || editDirty) handled = false;
    else if (code === 'Digit1' || code === 'Numpad1') choose('confirmed');
    else if (code === 'Digit2' || code === 'Numpad2') choose('no_answer');
    else if (code === 'Digit3' || code === 'Numpad3') choose('cancelled');
    else if (code === 'KeyC' && callLink.current) callLink.current.click();
    else handled = false;
    if (handled) event.preventDefault();
  };
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => keyHandler.current(event);
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, []);

  // ---- What the screen shows -------------------------------------------------
  const phone = order.customer.phone;
  const telUrl = buildCallUrl(phone);
  const message = useMemo(() => {
    const template = CONFIRMATION_TEMPLATES.find(item => item.id === getDefaultTemplateId()) || CONFIRMATION_TEMPLATES[0];
    return renderTemplate(template, {
      customer_name: order.customer.name || '—',
      order_number: order.order_number,
      amount: `${order.amount.toFixed(2)} ${order.currency}`,
      store_name: storeName || t('dashboard.confirmation.default_store_name', 'متجرك'),
    });
  }, [order, storeName, t]);
  const waUrl = buildWhatsappUrl(phone, message);

  const events = useMemo(() => (order.risk?.events ?? []).filter(event => event.type !== AI_REVIEW_EVENT), [order.risk?.events]);
  const reasons = useMemo(() => [...events]
    .sort((a, b) => Number(MERCHANT_LIST_SIGNALS.has(b.type)) - Number(MERCHANT_LIST_SIGNALS.has(a.type)) || (b.scoreImpact ?? 0) - (a.scoreImpact ?? 0)), [events]);
  const riskLine = reasons.length
    ? `${riskSignalLabel(reasons[0].type, language)}${reasons.length > 1 ? ` · +${reasons.length - 1}` : ''}`
    : t('dashboard.orders.no_reasons', 'لم تظهر أي إشارة خطر لهذه الطلبية.');
  const review = order.risk?.decision === 'REVIEW';
  const riskTitle = review ? t('dashboard.confirmation.screen.why_review', 'لماذا تحتاج مراجعة') : t('dashboard.confirmation.screen.why_score', 'سبب درجة الخطر');

  // Exact count of earlier orders with the same phone (API `customer_history`): by NUMBER, never "this
  // customer" (a phone can be shared). Each order counts once in its final state. null → «—».
  const history = order.customer_history ?? null;
  const show = (value: number | undefined) => (value === undefined ? '—' : String(value));
  const historyParts = history ? [
    { key: 'delivered', value: history.delivered, tone: 'text-[var(--ordium-success)]', label: t('dashboard.confirmation.screen.history_delivered', 'مُسلَّمة') },
    { key: 'returned', value: history.returned, tone: 'text-[var(--ordium-danger)]', label: t('dashboard.confirmation.screen.history_returned', 'مرتجعة') },
    { key: 'cancelled', value: history.cancelled, tone: 'text-[var(--ordium-danger)]', label: t('dashboard.confirmation.screen.history_cancelled', 'ملغاة') },
    { key: 'open', value: history.open, tone: 'text-[var(--ordium-text)]', label: t('dashboard.confirmation.screen.history_open', 'قيد المعالجة') },
  ] : [];

  const recent = (attempts ?? []).filter(item => item.outcome !== 'contact_started').slice(0, 3);
  const attemptLabel = attemptCount === null || maxAttempts === null ? null
    : fill(t('dashboard.confirmation.screen.attempt_of', 'المحاولة {n} من {max}'), { n: Math.min(attemptCount + 1, maxAttempts), max: maxAttempts });

  const remaining = until === null ? null : Math.max(0, Math.ceil((until - now) / 1000));
  const countdown = remaining === null ? null : `${Math.floor(remaining / 60)}:${String(remaining % 60).padStart(2, '0')}`;
  const claimText = remaining === 0
    ? t('dashboard.confirmation.screen.claim_expired', 'انتهى الحجز')
    : t('dashboard.confirmation.screen.claimed_for_you', 'محجوزة لك');

  const locked = Boolean(pending) || saving || busy;

  // ---- Editing the order (D14) ----
  const onEditSaved = (saved: Order, flags: string[]) => {
    setOrder(saved);
    setSavedFlags(flags);
    setEditVersion(version => version + 1);
    setUntil(Date.now() + CLAIM_TTL_MS); // every save renews the claim (D12)
  };
  const onEditConflict = (err: OrdiumApiError) => {
    const conflict = conflictMessage(err);
    if (!conflict) return false;
    finishedRef.current({ kind: 'conflict', message: conflict });
    return true;
  };
  const onEditDirty = useCallback((dirty: boolean) => setEditDirty(dirty), []);
  const card = 'rounded-[14px] md:rounded-2xl border border-[var(--ordium-border)] bg-[var(--ordium-surface)] p-3.5 md:p-5';
  const cardTitle = 'm-0 text-[15px] font-semibold text-[var(--ordium-subtle)]';

  const contactButtons = (
    <div className="grid grid-cols-2 gap-2.5 md:gap-3">
      {telUrl ? (
        <a ref={callLink} href={telUrl} onClick={() => contactStarted('manual_call')} aria-keyshortcuts={shortcutsEnabled ? 'C' : undefined}
          className="inline-flex min-h-[44px] items-center justify-center gap-2 rounded-[10px] bg-[var(--ordium-accent-fill)] text-[15px] font-semibold text-white no-underline hover:bg-[var(--ordium-accent-fill-hover)] hover:text-white focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--ordium-surface)]">
          <Phone className="w-[17px] h-[17px]" aria-hidden="true" />{t('dashboard.confirmation.screen.call', 'اتصال')}
          {shortcutsEnabled && <kbd className="hidden md:inline font-mono text-xs opacity-60" aria-hidden="true">C</kbd>}
        </a>
      ) : <span className="col-span-2 text-sm text-[var(--ordium-muted)]">{t('dashboard.confirmation.phone_missing', 'لا يوجد رقم هاتف صالح')}</span>}
      {waUrl && (
        <a href={waUrl} target="_blank" rel="noopener noreferrer" onClick={() => contactStarted('whatsapp')}
          className="inline-flex min-h-[44px] items-center justify-center gap-2 rounded-[10px] border border-[var(--ordium-border-strong)] text-[15px] font-medium text-[var(--ordium-text)] no-underline hover:bg-white/5 hover:text-[var(--ordium-text)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]">
          <MessageCircle className="w-[17px] h-[17px]" aria-hidden="true" />{t('dashboard.confirmation.screen.whatsapp', 'واتساب')}
        </a>
      )}
    </div>
  );

  const undoBanner = pending ? (
    <div role="status" className="relative overflow-hidden rounded-xl border border-[var(--ordium-signal)]/25 bg-[var(--ordium-signal)]/[0.06] px-4 py-1.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-sm text-[var(--ordium-text)]">
          {fill(t('dashboard.confirmation.screen.undo_pending', 'سيُسجَّل «{outcome}» ثم ننتقل إلى التالية'), { outcome: pending.label })}
        </span>
        <button type="button" onClick={undo} className="inline-flex min-h-11 items-center gap-1.5 px-2 text-sm font-semibold text-[var(--ordium-signal)] hover:underline underline-offset-4 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)] rounded-lg">
          <Undo2 className="w-4 h-4" aria-hidden="true" />{t('dashboard.confirmation.undo', 'تراجع')}
        </button>
      </div>
      <span key={pending.timer} aria-hidden="true" className="ordium-undo-progress absolute bottom-0 start-0 h-0.5 bg-[var(--ordium-signal)]/60" style={{ animationDuration: `${UNDO_WINDOW_MS}ms` }} />
    </div>
  ) : saving || busy ? (
    <p role="status" className="m-0 text-sm text-[var(--ordium-muted)]">
      {busy ? t('dashboard.confirmation.screen.opening_next', 'جارٍ فتح الطلبية التالية…') : t('dashboard.confirmation.saving', 'جارٍ الحفظ…')}
    </p>
  ) : error ? <p role="alert" className="m-0 text-sm text-[var(--ordium-danger)]">{error}</p>
    : editDirty ? (
      <p role="status" className={`m-0 text-sm ${leaveWarn ? 'text-[var(--ordium-warning)]' : 'text-[var(--ordium-muted)]'}`}>
        {t('dashboard.confirmation.edit.save_first', 'احفظ تعديل الطلبية أو تجاهله قبل تسجيل النتيجة.')}
        {leaveWarn && <> {t('dashboard.confirmation.edit.leave_again', 'اضغط مرة أخرى خلال 3 ثوانٍ للمغادرة دون حفظ التعديل.')}</>}
      </p>
    ) : null;

  return (
    <div ref={layer} role={phoneLayer ? 'dialog' : undefined} aria-modal={phoneLayer ? true : undefined} aria-labelledby={phoneLayer ? 'call-screen-title' : undefined}
      className="call-screen fixed inset-0 z-50 flex flex-col bg-[var(--ordium-canvas)] md:static md:z-auto md:min-h-[calc(100dvh-4.5rem)]" aria-busy={busy}>
      <header className="flex flex-none flex-wrap items-center justify-between gap-2 md:gap-4 border-b border-[var(--ordium-border)] bg-[var(--ordium-surface)] px-4 py-3.5 md:px-10 md:py-5">
        <div className="flex min-w-0 flex-1 items-center gap-3 md:gap-4">
          <button type="button" onClick={back} aria-label={t('dashboard.confirmation.screen.back_aria', 'رجوع إلى الطابور (يحرّر الحجز)')}
            className="inline-flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center gap-2 rounded-[10px] border border-[var(--ordium-border-strong)] px-0 md:px-3.5 text-[15px] text-[var(--ordium-muted)] hover:bg-white/5 hover:text-[var(--ordium-text)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]">
            <ChevronRight className="w-[18px] h-[18px] ltr:-scale-x-100" aria-hidden="true" />
            <span className="hidden md:inline">{t('dashboard.confirmation.screen.back', 'الطابور')}</span>
            {shortcutsEnabled && <kbd className="hidden md:inline font-mono text-xs opacity-60" aria-hidden="true">Esc</kbd>}
          </button>
          <div className="flex min-w-0 flex-col">
            <span className="hidden md:block text-[13px] text-[var(--ordium-subtle)] truncate">
              {t('dashboard.confirmation.screen.order', 'طلبية')} <span dir="ltr" className="font-mono">#{order.order_number}</span>{storeName ? ` · ${storeName}` : ''}
            </span>
            <h1 id="call-screen-title" ref={heading} tabIndex={-1} style={{ outline: 'none' }} className="m-0 truncate text-lg md:text-[22px] font-bold text-[var(--ordium-text)] focus:outline-none" dir="auto">{order.customer.name}</h1>
            <span className="md:hidden text-xs text-[var(--ordium-subtle)]">
              {[attemptLabel, countdown ? claimText : null].filter(Boolean).join(' · ')}{countdown ? <> {remaining === 0 ? null : <> <span dir="ltr" className="font-mono">{countdown}</span></>}</> : null}
            </span>
          </div>
        </div>
        <div className="hidden md:flex flex-wrap items-center gap-3">
          {countdown && (
            <span className={`inline-flex items-center gap-1.5 rounded-[14px] px-3 py-1.5 text-sm ${remaining === 0 ? 'bg-[var(--ordium-danger)]/12 text-[var(--ordium-danger)]' : 'bg-[var(--ordium-accent)]/10 text-[var(--ordium-accent-strong)]'}`}>
              <Clock className="w-4 h-4" aria-hidden="true" />{claimText}{remaining !== 0 && <> · <span dir="ltr" className="font-mono" role="timer" aria-live="off">{countdown}</span></>}
            </span>
          )}
          {attemptLabel && <span className="rounded-[14px] bg-[var(--ordium-warning)]/12 px-3 py-1.5 text-sm text-[var(--ordium-warning)]">{attemptLabel}</span>}
        </div>
      </header>

      <div className="flex-1 overflow-y-auto overscroll-contain md:overflow-visible">
        {notice && (
          <p role="status" className={`mx-4 mt-4 md:mx-10 md:mt-6 mb-0 rounded-xl border px-4 py-2.5 text-sm ${notice.tone === 'warning' ? 'border-[var(--ordium-warning)]/25 bg-[var(--ordium-warning)]/[0.08] text-[var(--ordium-text)]' : 'border-[var(--ordium-signal)]/25 bg-[var(--ordium-signal)]/[0.06] text-[var(--ordium-text)]'}`}>
            {notice.text}
          </p>
        )}
        <div className="flex flex-col gap-3 p-4 md:flex-row md:flex-wrap md:items-start md:gap-6 md:px-10 md:py-6">
          <section aria-label={t('dashboard.confirmation.screen.contact_section', 'الاتصال والزبون')} className="flex flex-col gap-3 md:gap-4 md:flex-[1_1_340px] md:min-w-0">
            {/* Phone: the two contact buttons lead; desktop: the number above them in a card. */}
            <div className="md:hidden">{contactButtons}</div>
            <div className={`hidden md:flex flex-col gap-4 ${card}`}>
              <span dir="ltr" className="font-mono text-[26px] text-end text-[var(--ordium-text)]">{formatPhone(phone) || '—'}</span>
              {contactButtons}
            </div>

            <div className={`md:hidden rounded-xl border px-3.5 py-3 text-sm leading-relaxed ${review ? 'border-[var(--ordium-warning)]/25 bg-[var(--ordium-warning)]/[0.08]' : 'border-[var(--ordium-border)] bg-[var(--ordium-surface)]'} text-[var(--ordium-text)]`}>
              <span className="sr-only">{riskTitle}: </span>{riskLine}
            </div>
            <div className={`hidden md:flex flex-col gap-3 ${card}`}>
              <h2 className={cardTitle}>{riskTitle}</h2>
              <p className="m-0 text-[15px] leading-relaxed text-[var(--ordium-text)]">{riskLine}</p>
            </div>

            <div className={`hidden md:flex flex-col gap-3 ${card}`}>
              <h2 className={cardTitle}>{t('dashboard.confirmation.screen.history', 'طلبيات سابقة بنفس الرقم')}</h2>
              {history ? (
                <>
                  <p className="m-0 text-[28px] font-bold leading-none text-[var(--ordium-text)]">{show(history.previous_orders)}</p>
                  <dl className="m-0 grid grid-cols-4 gap-2 text-center">
                    {historyParts.map(part => (
                      <div key={part.key} className="flex flex-col"><dd className={`m-0 order-1 text-[22px] font-bold ${part.tone}`}>{show(part.value)}</dd><dt className="order-2 text-[13px] text-[var(--ordium-muted)]">{part.label}</dt></div>
                    ))}
                  </dl>
                </>
              ) : <p className="m-0 text-[22px] font-bold text-[var(--ordium-muted)]" aria-label={t('dashboard.confirmation.screen.history', 'طلبيات سابقة بنفس الرقم')}>—</p>}
            </div>

            <div className={`hidden md:flex flex-col gap-2.5 ${card}`}>
              <h2 className={cardTitle}>{t('dashboard.confirmation.screen.recent', 'آخر المحاولات')}</h2>
              {attempts === null && !attemptsError && <div className="h-4 w-48 rounded bg-white/[0.06] animate-pulse" aria-hidden="true" />}
              {attemptsError && <p className="m-0 text-sm text-[var(--ordium-muted)]">{t('dashboard.confirmation.load_error', 'تعذر تحميل سجل التأكيد')}</p>}
              {attempts !== null && recent.length === 0 && <p className="m-0 text-sm text-[var(--ordium-muted)]">{t('dashboard.confirmation.screen.recent_none', 'أول اتصال بهذه الطلبية.')}</p>}
              {recent.map(item => (
                <div key={item.id} className="flex items-baseline justify-between gap-3 text-sm">
                  <span className="min-w-0 text-[var(--ordium-text)]">
                    {outcomeLabel(item.outcome)}
                    {item.reason_code && item.outcome === 'cancelled' ? ` · ${reasonLabel(item.reason_code)}` : ''}
                    {item.notes ? <span dir="auto"> — «{item.notes}»</span> : null}
                  </span>
                  <span className="shrink-0 text-[var(--ordium-subtle)] tabular-nums">
                    {item.channel === 'whatsapp' ? t('dashboard.confirmation.channel_whatsapp', 'واتساب') : t('dashboard.confirmation.channel_call', 'اتصال يدوي')} · {formatCallTime(item.created_at, language, t)}
                  </span>
                </div>
              ))}
            </div>
          </section>

          <div className="flex flex-col gap-3 md:flex-[1.4_1_420px] md:min-w-0">
            <OrderEditForm
              key={editVersion}
              order={order}
              baseTotal={baseTotal.current}
              layout="call"
              disabled={locked}
              savedFlags={savedFlags}
              onSaved={onEditSaved}
              onDirtyChange={onEditDirty}
              onConflict={onEditConflict}
              scope={requestScope.current}
            />
            {/* Phone: history and the note sit under the order (the footer keeps only the results). */}
            <p className="md:hidden m-0 px-1 text-[13px] text-[var(--ordium-muted)]">
              {history
                ? fill(t('dashboard.confirmation.screen.history_line', '{orders} طلبيات سابقة بنفس الرقم · {delivered} مُسلَّمة · {returned} مرتجعة · {cancelled} ملغاة · {open} قيد المعالجة'), { orders: show(history.previous_orders), delivered: show(history.delivered), returned: show(history.returned), cancelled: show(history.cancelled), open: show(history.open) })
                : `${t('dashboard.confirmation.screen.history', 'طلبيات سابقة بنفس الرقم')}: —`}
            </p>
            {recent.length > 0 && (
              <ul className="md:hidden m-0 flex list-none flex-col gap-1 px-1 text-[13px] text-[var(--ordium-muted)]" aria-label={t('dashboard.confirmation.screen.recent', 'آخر المحاولات')}>
                {recent.map(item => (
                  <li key={item.id}>{outcomeLabel(item.outcome)}{item.notes ? <span dir="auto"> — «{item.notes}»</span> : null} · {formatCallTime(item.created_at, language, t)}</li>
                ))}
              </ul>
            )}
            <label className="md:hidden flex">
              <span className="sr-only">{t('dashboard.confirmation.screen.note_label', 'ملاحظة')}</span>
              <input type="text" value={note} maxLength={1000} onChange={event => setNote(event.target.value)}
                placeholder={t('dashboard.confirmation.screen.note_placeholder', 'ملاحظة (اختيارية)')}
                className="min-h-[44px] flex-1 rounded-[10px] border border-[var(--ordium-border-strong)] bg-[var(--ordium-surface-raised)] px-3.5 text-[15px] text-[var(--ordium-text)] placeholder:text-[var(--ordium-subtle)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]" />
            </label>
            {shortcutsEnabled && (
              <p className="hidden md:block m-0 text-[13px] text-[var(--ordium-subtle)]">
                {t('dashboard.confirmation.screen.keys_hint', 'اختصارات: 1 مؤكَّد · 2 لا يرد · 3 ملغى · C اتصال · N التالية · Esc رجوع')}
              </p>
            )}
          </div>
        </div>
      </div>

      <OutcomeBar
        note={note}
        onNoteChange={setNote}
        disabled={locked || editDirty}
        showKeys={shortcutsEnabled}
        onOutcome={(outcome: MainOutcome) => choose(outcome)}
        onMore={onMore}
        banner={undoBanner}
      />

      <CancelReasonSheet isOpen={sheet === 'cancel'} onClose={() => setSheet(null)} onPick={reason => choose('cancelled', { reason })} />
      <CallbackPicker
        isOpen={sheet === 'callback' || sheet === 'postponed'}
        mode={sheet === 'postponed' ? 'postponed' : 'callback'}
        callHours={callHours}
        onClose={() => setSheet(null)}
        onPick={at => choose(sheet === 'postponed' ? 'postponed' : 'callback', { at })}
      />
    </div>
  );
};
