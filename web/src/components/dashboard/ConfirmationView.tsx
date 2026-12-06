import React, { useCallback, useEffect, useRef, useState } from 'react';
import { OrderConfirmationMetrics } from './OrderConfirmationMetrics';
import { ConfirmationQueue, type OpenOrderOptions } from './confirmation/ConfirmationQueue';
import { CallScreen, type CallFinish, type CallNotice } from './confirmation/CallScreen';
import type { CallHours } from './confirmation/CallbackPicker';
import { OrderDetailDrawer } from './OrderDetailDrawer';
import { FormAlert } from '../common/FormAlert';
import { useLanguage } from '../../i18n/LanguageContext';
import { ordiumClient } from '../../lib/api/client';
import type { Order } from '../../lib/api/types';

interface ConfirmationViewProps {
  storeName?: string;
  /** Metrics below the queue, for members who cannot open Analytics (where they live otherwise). */
  showMetrics?: boolean;
  /** Opens Settings › قواعد الاتصال; given only to members who may change settings. */
  onOpenSettings?: () => void;
}

type Scope = ReturnType<typeof ordiumClient.requestScope>;
interface OpenOrder { order: Order; readOnly: boolean; readOnlyReason?: string }
/** `claim` numbers every claim, so the same order claimed again gets a fresh call screen. */
interface OpenCall { order: Order; claimedUntil: string | null; attemptCount: number | null; maxAttempts: number | null; claim: number }
/** A claim this member holds on the open order, with the scope it was taken in. */
interface HeldClaim { orderId: string; scope: Scope }

const DEFAULT_CALL_HOURS: CallHours = { start: '08:00', end: '21:00' };
const release = (claim: HeldClaim, keepalive = false) =>
  ordiumClient.releaseOrder(claim.orderId, { scope: claim.scope, keepalive }).catch(() => undefined);
const announceQueueChange = () => window.dispatchEvent(new Event('ordium:confirmation-updated'));

/**
 * Confirmation workspace: the call queue. Its settings live in Settings › التأكيد and its
 * metrics in Analytics › التأكيد.
 * A claimed order opens the call screen in place of the page; one opened read-only
 * (someone else holds it, or the member cannot confirm) opens the order drawer.
 */
export const ConfirmationView: React.FC<ConfirmationViewProps> = ({ storeName, showMetrics = false, onOpenSettings }) => {
  const { t } = useLanguage();
  const [call, setCall] = useState<OpenCall | null>(null);
  const [drawer, setDrawer] = useState<OpenOrder | null>(null);
  const [openError, setOpenError] = useState<string | null>(null);
  const [notice, setNotice] = useState<CallNotice | null>(null);
  const [advancing, setAdvancing] = useState(false);
  const [callHours, setCallHours] = useState<CallHours>(DEFAULT_CALL_HOURS);
  // The merchant's attempt limit once known; a claim response carries it too.
  const [maxAttempts, setMaxAttempts] = useState<number | null>(null);
  const request = useRef(0);
  const claims = useRef(0);
  // The order on the call screen, for "next" to skip it (needs_review reopens it at the front).
  const callOrderId = useRef<string | null>(null);
  callOrderId.current = call?.order.id ?? null;
  // Kept in a ref so unmount and pagehide release exactly what is held, not a stale render's view.
  const held = useRef<HeldClaim | null>(null);

  useEffect(() => {
    let active = true;
    ordiumClient.getConfirmationSettings().then(settings => {
      if (!active) return;
      if (settings.call_hours_start && settings.call_hours_end) setCallHours({ start: settings.call_hours_start, end: settings.call_hours_end });
      if (settings.max_attempts) setMaxAttempts(settings.max_attempts);
    }).catch(() => undefined);
    return () => { active = false; };
  }, []);

  // Leaving the page (tab, store or environment switch remounts this view; closing the
  // browser tab) frees the order for the rest of the team. A page kept in the
  // back/forward cache (`persisted`) is still open, so its claim stays.
  useEffect(() => {
    const onPageHide = (event: PageTransitionEvent) => {
      if (event.persisted) return;
      if (held.current) { void release(held.current, true); held.current = null; }
    };
    window.addEventListener('pagehide', onPageHide);
    return () => {
      window.removeEventListener('pagehide', onPageHide);
      // An open still in flight finds a newer request number and releases its own claim.
      request.current += 1;
      if (held.current) { void release(held.current); held.current = null; }
    };
  }, []);

  // The one place the queue hands an order over.
  const onOpenOrder = useCallback(async (orderId: string, options: OpenOrderOptions = {}) => {
    const current = ++request.current;
    const claim: HeldClaim | null = options.claimed ? { orderId, scope: ordiumClient.requestScope() } : null;
    setOpenError(null);
    try {
      const order = await ordiumClient.getOrder(orderId);
      if (current !== request.current) { if (claim) void release(claim); return; }
      // Opening another order hands back the one held before.
      if (held.current && held.current.orderId !== orderId) void release(held.current);
      held.current = claim;
      if (claim) {
        setDrawer(null);
        setCall({ order, claimedUntil: options.claimedUntil ?? null, attemptCount: options.attemptCount ?? null, maxAttempts: options.maxAttempts ?? null, claim: ++claims.current });
      } else {
        setDrawer({ order, readOnly: Boolean(options.readOnly), readOnlyReason: options.readOnlyReason });
      }
    } catch (error) {
      if (claim) void release(claim);
      if (current === request.current) {
        setCall(null);
        setOpenError(`${t('dashboard.confirmation.queue.open_error', 'تعذّر فتح الطلبية')}${error instanceof Error && error.message ? ` — ${error.message}` : ''}`);
      }
    }
  }, [t]);

  /** Back to the queue. `saved`: a result was just recorded, so the server already freed the claim. */
  const backToQueue = useCallback((saved = false) => {
    request.current += 1;
    const claim = held.current;
    held.current = null;
    if (claim && !saved) void release(claim).then(announceQueueChange);
    else announceQueueChange();
    setAdvancing(false);
    setCall(null);
  }, []);

  /** After a result, a conflict or "next": claim the next due order (204 → the queue's empty state). */
  const advance = useCallback(async (result: CallFinish) => {
    const current = ++request.current;
    const next: CallNotice | null = result.kind === 'conflict' ? { tone: 'warning', text: result.message } : null;
    // A saved result or a lost claim leaves nothing to release; "next" without a result does
    // (the server's next releases it too, but keeps it when nothing else is due).
    if (result.kind !== 'skip') held.current = null;
    setNotice(next);
    setAdvancing(true);
    const finished = callOrderId.current;
    try {
      const claim = await ordiumClient.claimNext(finished ? [finished] : []);
      if (current !== request.current) {
        if (claim) void release({ orderId: claim.order_id, scope: ordiumClient.requestScope() });
        return;
      }
      if (!claim) {
        if (held.current) { void release(held.current); held.current = null; }
        setCall(null);
        const done = t('dashboard.confirmation.screen.queue_done', 'لا طلبيات أخرى للاتصال الآن.');
        setNotice(next ? { ...next, text: `${next.text} ${done}` } : { tone: 'info', text: done });
        announceQueueChange();
        return;
      }
      // The server released this member's earlier claim when it handed out the new one.
      held.current = null;
      await onOpenOrder(claim.order_id, { claimed: true, claimedUntil: claim.claimed_until, attemptCount: claim.attempt_count, maxAttempts: claim.max_attempts });
    } catch (error) {
      if (current !== request.current) return;
      if (held.current) { void release(held.current); held.current = null; }
      setCall(null);
      setOpenError(`${t('dashboard.confirmation.queue.claim_error', 'تعذّر حجز الطلبية')}${error instanceof Error && error.message ? ` — ${error.message}` : ''}`);
      announceQueueChange();
    } finally {
      setAdvancing(false);
    }
  }, [onOpenOrder, t]);

  const closeDrawer = () => {
    request.current += 1;
    if (held.current) {
      const claim = held.current;
      held.current = null;
      void release(claim).then(announceQueueChange);
    }
    setDrawer(null);
  };

  // A saved result already frees the claim on the server; no release needed afterwards.
  const onRecorded = (orderId: string, outcome: string) => {
    if (outcome !== 'contact_started' && held.current?.orderId === orderId) held.current = null;
  };

  return (
    <>
      <div className={`dashboard-content space-y-6 sm:space-y-8 ${call ? 'hidden' : ''}`}>
        {notice && !call && (
          <p role="status" className={`m-0 rounded-xl border px-4 py-2.5 text-sm text-[var(--ordium-text)] ${notice.tone === 'warning' ? 'border-[var(--ordium-warning)]/25 bg-[var(--ordium-warning)]/[0.08]' : 'border-[var(--ordium-signal)]/25 bg-[var(--ordium-signal)]/[0.06]'}`}>
            {notice.text}
          </p>
        )}
        <ConfirmationQueue paused={Boolean(call)} maxAttempts={maxAttempts} onOpenOrder={async (id, options) => { setNotice(null); await onOpenOrder(id, options); }} />
        {openError && <FormAlert message={openError} />}
        {showMetrics && <OrderConfirmationMetrics />}
        {onOpenSettings && (
          <p className="m-0 text-sm">
            <button type="button" onClick={onOpenSettings} className="min-h-11 text-[var(--ordium-signal)] hover:underline underline-offset-4 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)] rounded">
              {t('dashboard.confirmation.settings_link', 'إعدادات التأكيد')}
            </button>
          </p>
        )}
      </div>
      {/* One tree at every width: CSS makes it full screen on phones, so a rotation keeps its state. */}
      {call && (
        <CallScreen
          key={`${call.order.id}:${call.claim}`}
          order={call.order}
          claimedUntil={call.claimedUntil}
          storeName={storeName}
          attemptCount={call.attemptCount}
          maxAttempts={call.maxAttempts ?? maxAttempts}
          callHours={callHours}
          busy={advancing}
          notice={notice}
          onBack={backToQueue}
          onFinished={result => { void advance(result); }}
        />
      )}
      <OrderDetailDrawer
        order={drawer?.order ?? null}
        isOpen={Boolean(drawer)}
        onClose={closeDrawer}
        storeName={storeName}
        readOnly={drawer?.readOnly}
        readOnlyReason={drawer?.readOnlyReason}
        onConfirmationRecorded={onRecorded}
      />
    </>
  );
};
