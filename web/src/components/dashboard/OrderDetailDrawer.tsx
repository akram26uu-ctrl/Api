/**
 * ORDIUM Order Detail Inspector Drawer
 * Merchant-facing order details, risk summary, manual confirmation, and activity history.
 */

import React, { useEffect, useMemo, useRef, useState } from 'react';
import { riskSignalLabel } from '../../lib/riskSignals';
import { Order, RiskOutcome, OrderConfirmationAttempt, AutomaticConfirmationStatus, Shipment } from '../../lib/api/types';
import { shippingApi } from '../../lib/api/shipping';
import { ShipmentStatusBadge } from './ShipmentStatusBadge';
import { Drawer } from '../common/Drawer';
import { RiskBadge } from '../common/RiskBadge';
import { RiskScoreGauge } from '../common/RiskScoreGauge';
import { Button } from '../common/Button';
import { useLanguage } from '../../i18n/LanguageContext';
import {
  User,
  Smartphone,
  Cpu,
  MapPin,
  Globe,
  Clock,
  ShieldAlert,
  CheckCircle2,
  AlertTriangle,
  MessageCircle,
  PhoneCall,
  PackageCheck,
  Loader2,
  Send,
  BadgeCheck,
  ChevronLeft,
  ChevronRight,
  Undo2,
  ChevronDown,
  Truck,
  Pencil,
} from 'lucide-react';
import { ordiumClient } from '../../lib/api/client';
import { PhoneListControl } from './PhoneListControl';
import { usePermissions } from '../../lib/permissions';
import { CONFIRMATION_TEMPLATES, renderTemplate, getDefaultTemplateId, setDefaultTemplateId } from '../../lib/confirmationTemplates';
import { callUrl as buildCallUrl, whatsappUrl as buildWhatsappUrl } from '../../lib/contact';
import { useConfirmationLabel } from './ConfirmationChip';
import { EditedAfterScoringBadge, focusEditActions, LEAVE_CONFIRM_MS, OrderEditForm } from './confirmation/OrderEditForm';

/** Contact outcomes that save after a short undo window instead of at once. */
const UNDOABLE_OUTCOMES = new Set<OrderConfirmationAttempt['outcome']>(['confirmed', 'no_answer', 'callback_requested']);
const UNDO_WINDOW_MS = 5000;
const SHORTCUTS_STORAGE_KEY = 'ordium_order_shortcuts_enabled';

interface PendingContact {
  orderId: string;
  orderNumber: string;
  outcome: OrderConfirmationAttempt['outcome'];
  channel: 'whatsapp' | 'manual_call';
  notes?: string;
  previousStatus: string;
  timer: number;
}

// The merchant's own block/trust decision explains the outcome by itself, so it
// always leads the reasons even when its impact is negative (trust).
const MERCHANT_LIST_SIGNALS = new Set(['phone_blocklisted', 'phone_trustlisted']);
// The AI verdict has its own card, so it is not repeated in the ordinary signal list.
const AI_REVIEW_EVENT = 'ai_review';

interface OrderDetailDrawerProps {
  order: Order | null;
  isOpen: boolean;
  onClose: () => void;
  storeName?: string;
  onUpdateOutcome?: (orderId: string, outcome: RiskOutcome) => void;
  /** Called once a contact outcome is actually saved, so the list row can update in place. */
  onConfirmationRecorded?: (orderId: string, outcome: OrderConfirmationAttempt['outcome']) => void;
  /** Queue navigation: the drawer is the agent's workspace, so moving to the
      next order must not require closing it and hunting for the next row. */
  onPrevious?: () => void;
  onNext?: () => void;
  positionLabel?: string;
  /** Opened from the confirmation queue while another member holds the order (D12): view only. */
  readOnly?: boolean;
  /** Why it is view only (e.g. "يعمل عليها سارة الآن"), shown at the top of the drawer. */
  readOnlyReason?: string;
  /** Called after the order was edited here (D14), so the list row can show the new values. */
  onOrderEdited?: (order: Order) => void;
}

/** Shipment states in which nothing has reached a carrier yet (the order can still be edited). */
const UNSENT_SHIPMENT_STATUSES = new Set(['pending_dispatch', 'cancelled', 'dispatch_failed']);

export const OrderDetailDrawer: React.FC<OrderDetailDrawerProps> = ({
  order: orderProp,
  isOpen,
  onClose,
  storeName,
  onUpdateOutcome,
  onConfirmationRecorded,
  onPrevious,
  onNext,
  positionLabel,
  readOnly = false,
  readOnlyReason,
  onOrderEdited
}) => {
  const { t, language } = useLanguage();
  // Editing (D14): the saved order replaces the one passed in until another order is opened.
  const [edited, setEdited] = useState<{ order: Order; flags: string[]; version: number } | null>(null);
  const [editOpen, setEditOpen] = useState(false);
  const [editBase, setEditBase] = useState<{ id: string; total: number } | null>(null);
  const order = edited && orderProp && edited.order.id === orderProp.id ? edited.order : orderProp;
  useEffect(() => { setEdited(null); setEditOpen(false); setEditBase(null); }, [orderProp?.id]);
  // An unsaved edit: previous / next / close only warn (and focus save) the first time; the same
  // action again within LEAVE_CONFIRM_MS proceeds and drops the edit — as in the call screen.
  const [editDirty, setEditDirty] = useState(false);
  const editDirtyRef = useRef(false);
  editDirtyRef.current = editDirty;
  const onEditDirty = React.useCallback((dirty: boolean) => setEditDirty(dirty), []);
  const leaveArm = useRef<{ action: string; at: number } | null>(null);
  const [leaveWarn, setLeaveWarn] = useState(false);
  useEffect(() => {
    if (!leaveWarn) return;
    const timer = window.setTimeout(() => setLeaveWarn(false), LEAVE_CONFIRM_MS);
    return () => window.clearTimeout(timer);
  }, [leaveWarn]);
  const guardLeave = (action: string, go?: () => void) => {
    if (!go) return false;
    if (editDirtyRef.current) {
      const armed = leaveArm.current;
      if (!armed || armed.action !== action || Date.now() - armed.at > LEAVE_CONFIRM_MS) {
        leaveArm.current = { action, at: Date.now() };
        setLeaveWarn(true);
        focusEditActions();
        return true;
      }
    }
    leaveArm.current = null;
    setLeaveWarn(false);
    setEditDirty(false);
    go();
    return true;
  };
  const goPrevious = onPrevious ? () => { guardLeave('previous', onPrevious); } : undefined;
  const goNext = onNext ? () => { guardLeave('next', onNext); } : undefined;
  const access = usePermissions();
  // Read-only members (no orders.confirm) see the order but not the actions they cannot take.
  const canConfirm = access.has('orders.confirm') && !readOnly;
  const confirmationLabel = useConfirmationLabel();
  const [activeTab, setActiveTab] = useState<'overview' | 'signals' | 'timeline'>('overview');
  const [isUpdatingOutcome, setIsUpdatingOutcome] = useState(false);
  const [confirmationAttempts, setConfirmationAttempts] = useState<OrderConfirmationAttempt[]>([]);
  const [confirmationStatus, setConfirmationStatus] = useState('pending');
  const [automaticStatus, setAutomaticStatus] = useState<AutomaticConfirmationStatus | null>(null);
  const [confirmationLoading, setConfirmationLoading] = useState(false);
  const [confirmationNote, setConfirmationNote] = useState('');
  const [contactChannel, setContactChannel] = useState<'whatsapp' | 'manual_call'>('whatsapp');
  const [selectedTemplateId, setSelectedTemplateId] = useState<string>(getDefaultTemplateId);
  const [sendState, setSendState] = useState<'idle' | 'sending' | 'sent' | 'error'>('idle');
  const [confirmationError, setConfirmationError] = useState<string | null>(null);
  const [outcomeError, setOutcomeError] = useState<string | null>(null);
  const [outcomeSaved, setOutcomeSaved] = useState<string | null>(null);
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [savedContact, setSavedContact] = useState<string | null>(null);
  const [templatesOpen, setTemplatesOpen] = useState<boolean | null>(null);
  useEffect(() => { setConfirmCancel(false); setSavedContact(null); setOutcomeSaved(null); setTemplatesOpen(null); setOutcomeError(null); }, [order?.id]);

  useEffect(() => {
    if (!isOpen || !order) return;
    let active = true;
    setConfirmationLoading(true);
    setConfirmationError(null);
    setSendState('idle');
    setAutomaticStatus(null);
    ordiumClient.getConfirmationAttempts(order.id).then(result => {
      if (!active) return;
      setConfirmationAttempts(result.data || []);
      setConfirmationStatus(result.status || 'pending');
      setAutomaticStatus(result.automatic ?? null);
    }).catch(err => {
      if (active) setConfirmationError((err as Error)?.message || t('dashboard.confirmation.load_error', 'تعذر تحميل سجل التأكيد'));
    }).finally(() => { if (active) setConfirmationLoading(false); });
    return () => { active = false; };
  }, [isOpen, order?.id]);

  // The order's parcel, if one exists. Fetched lazily when the drawer opens; any failure just hides the block.
  const [shipment, setShipment] = useState<Shipment | null>(null);
  useEffect(() => {
    setShipment(null);
    if (!isOpen || !order) return;
    let active = true;
    const orderId = order.id;
    shippingApi.listShipments({ q: order.order_number, limit: 20 })
      .then(result => { if (active) setShipment((result.data || []).find(item => item.order_id === orderId) ?? null); })
      .catch(() => { /* optional context only */ });
    return () => { active = false; };
  }, [isOpen, order?.id]);

  // Hooks must run on every render: this sits above the `if (!order)` return
  // (calling it after that return crashed the drawer when an order was opened).
  const memoTemplate = CONFIRMATION_TEMPLATES.find(template => template.id === selectedTemplateId) || CONFIRMATION_TEMPLATES[0];
  const renderedMessage = useMemo(() => order ? renderTemplate(memoTemplate, {
    customer_name: order.customer.name || '—',
    order_number: order.order_number,
    amount: `${order.amount.toFixed(2)} ${order.currency}`,
    store_name: storeName || t('dashboard.confirmation.default_store_name', 'متجرك')
  }) : '', [memoTemplate, order?.customer.name, order?.order_number, order?.amount, order?.currency, storeName]);

  // Keyboard shortcuts for confirmation staff. event.code is the physical key,
  // so they work the same with an Arabic or French (AZERTY) keyboard layout.
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  // Single-key shortcuts can be switched off (WCAG 2.1.4): they clash with screen-reader keys.
  const [shortcutsEnabled, setShortcutsEnabled] = useState<boolean>(() => { try { return localStorage.getItem(SHORTCUTS_STORAGE_KEY) !== 'false'; } catch { return true; } });
  const toggleShortcuts = () => setShortcutsEnabled(enabled => { const next = !enabled; try { localStorage.setItem(SHORTCUTS_STORAGE_KEY, String(next)); } catch { /* preference only */ } return next; });
  const shortcutHandler = useRef<(code: string) => boolean>(() => false);

  // Undo window: confirmed / no answer / callback save after a few seconds, so a mistyped
  // key or a wrong tap can be taken back. Moving to another order keeps the timer running;
  // closing the drawer or leaving the page saves at once.
  const [pendingContact, setPendingContact] = useState<PendingContact | null>(null);
  const [commitError, setCommitError] = useState<string | null>(null);
  const pendingRef = useRef<PendingContact | null>(null);
  const currentOrderId = useRef<string | null>(null);
  currentOrderId.current = order?.id ?? null;
  const recordedRef = useRef(onConfirmationRecorded);
  recordedRef.current = onConfirmationRecorded;

  const commitContact = async (contact: Omit<PendingContact, 'timer' | 'previousStatus'>) => {
    try {
      const attempt = await ordiumClient.recordConfirmationAttempt(contact.orderId, { channel: contact.channel, outcome: contact.outcome, notes: contact.notes });
      if (currentOrderId.current === contact.orderId) setConfirmationAttempts(prev => [attempt, ...prev].slice(0, 50));
      recordedRef.current?.(contact.orderId, contact.outcome);
      return true;
    } catch (err) {
      setCommitError(`${contact.orderNumber}: ${(err as Error)?.message || t('dashboard.confirmation.save_error', 'تعذر حفظ نتيجة التأكيد')}`);
      return false;
    }
  };
  const flushPending = () => {
    const pending = pendingRef.current;
    if (!pending) return;
    window.clearTimeout(pending.timer);
    pendingRef.current = null;
    setPendingContact(null);
    void commitContact(pending);
  };
  const undoPending = () => {
    const pending = pendingRef.current;
    if (!pending) return;
    window.clearTimeout(pending.timer);
    pendingRef.current = null;
    setPendingContact(null);
    if (currentOrderId.current === pending.orderId) {
      setConfirmationStatus(pending.previousStatus);
      setSavedContact(null);
      setConfirmationNote(pending.notes || '');
    }
  };
  useEffect(() => () => flushPending(), []);
  useEffect(() => {
    const onLeave = () => flushPending();
    window.addEventListener('pagehide', onLeave);
    return () => window.removeEventListener('pagehide', onLeave);
  }, []);
  const handleClose = () => { guardLeave('close', () => { setEditOpen(false); flushPending(); onClose(); }); };

  useEffect(() => {
    if (!isOpen || !shortcutsEnabled) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.ctrlKey || event.metaKey || event.altKey || event.repeat) return;
      const target = event.target as HTMLElement | null;
      if (target && (target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName))) return;
      // "?" sits on different keys per layout (Shift+/ QWERTY, Shift+, AZERTY, ؟ Arabic): match the character.
      const isHelp = event.key === '?' || event.key === '؟' || (event.shiftKey && event.code === 'Slash');
      const code = isHelp ? 'Help' : event.shiftKey ? '' : event.code;
      if (code && shortcutHandler.current(code)) event.preventDefault();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [isOpen, shortcutsEnabled]);

  if (!order) return null;

  // «تعديل» (D14): members who confirm orders, while it is pending or confirmed.
  const canEdit = canConfirm && (order.status === 'pending' || order.status === 'confirmed');
  const editLocked = shipment && !UNSENT_SHIPMENT_STATUSES.has(shipment.status) ? 'shipment_sent' : null;
  const openEdit = () => {
    if (!editBase || editBase.id !== order.id) setEditBase({ id: order.id, total: order.amount });
    setEditOpen(true);
  };
  const onEditSaved = (saved: Order, flags: string[]) => {
    setEdited(prev => ({ order: saved, flags, version: (prev?.version ?? 0) + 1 }));
    onOrderEdited?.(saved);
  };

  const recordConfirmation = async (outcome: OrderConfirmationAttempt['outcome']) => {
    setConfirmationError(null);
    setCommitError(null);
    const notes = confirmationNote.trim() || undefined;
    if (UNDOABLE_OUTCOMES.has(outcome)) {
      flushPending();
      const contact = { orderId: order.id, orderNumber: order.order_number, outcome, channel: contactChannel, notes, previousStatus: confirmationStatus };
      const timer = window.setTimeout(() => {
        if (pendingRef.current?.timer !== timer) return;
        pendingRef.current = null;
        setPendingContact(null);
        void commitContact(contact);
      }, UNDO_WINDOW_MS);
      pendingRef.current = { ...contact, timer };
      setPendingContact(pendingRef.current);
      setConfirmationStatus(outcome);
      setConfirmationNote('');
      setSavedContact(outcome);
      return;
    }
    // Cancelling (already behind its own question) and "contact started" save at once.
    setConfirmationLoading(true);
    const saved = await commitContact({ orderId: order.id, orderNumber: order.order_number, outcome, channel: contactChannel, notes });
    if (saved) {
      setConfirmationStatus(outcome);
      setConfirmationNote('');
      setConfirmCancel(false);
      if (outcome !== 'contact_started') setSavedContact(outcome);
    }
    setConfirmationLoading(false);
  };

  shortcutHandler.current = (code: string) => {
    if (code === 'Help') { setShortcutsOpen(open => !open); return true; }
    if (code === 'KeyJ') { if (goNext) goNext(); return Boolean(goNext); }
    if (code === 'KeyK') { if (goPrevious) goPrevious(); return Boolean(goPrevious); }
    if (code === 'KeyU') { if (pendingRef.current) { undoPending(); return true; } return false; }
    if (confirmationLoading || !canConfirm || editDirty) return false;
    if (code === 'KeyC') { void recordConfirmation('confirmed'); return true; }
    if (code === 'KeyN') { void recordConfirmation('no_answer'); return true; }
    if (code === 'KeyR') { void recordConfirmation('callback_requested'); return true; }
    // Cancelling is not reversible: the key only opens the confirmation question.
    if (code === 'KeyX') { setActiveTab('overview'); setConfirmCancel(true); return true; }
    return false;
  };

  const productSummary = (order.items || []).map(item => `${item.name} × ${item.quantity}`).join('، ') || '—';
  const selectedTemplate = CONFIRMATION_TEMPLATES.find(template => template.id === selectedTemplateId) || CONFIRMATION_TEMPLATES[0];
  const whatsappUrl = buildWhatsappUrl(order.customer.phone, renderedMessage);
  const callUrl = buildCallUrl(order.customer.phone);
  const address = order.shipping_address;
  const addressLine = [address?.street1, address?.city, address?.state].filter(Boolean).join('، ');

  const sendWhatsAppConfirmation = async () => {
    if (!whatsappUrl) return;
    setSendState('sending');
    setConfirmationError(null);
    try {
      const attempt = await ordiumClient.recordConfirmationAttempt(order.id, { channel: 'whatsapp', outcome: 'contact_started', notes: confirmationNote.trim() || undefined });
      setConfirmationAttempts(prev => [attempt, ...prev].slice(0, 50));
      onConfirmationRecorded?.(order.id, 'contact_started');
      window.open(whatsappUrl, '_blank', 'noopener,noreferrer');
      setSendState('sent');
    } catch (err) {
      setSendState('error');
      setConfirmationError((err as Error)?.message || t('dashboard.confirmation.save_error', 'تعذر حفظ نتيجة التأكيد'));
    }
  };

  const handleOutcome = async (outcome: RiskOutcome, reason?: string, label?: string) => {
    setIsUpdatingOutcome(true);
    setOutcomeError(null); setOutcomeSaved(null);
    try {
      await ordiumClient.updateOrderOutcome(order.id, outcome, reason);
      onUpdateOutcome?.(order.id, outcome);
      setOutcomeSaved(label || null);
    } catch (err) {
      setOutcomeError((err as Error)?.message || t('dashboard.orders.outcome_update_error', 'Could not update the order outcome. Please retry.'));
    } finally {
      setIsUpdatingOutcome(false);
    }
  };

  const outcomeButtons = !canConfirm ? <p className="text-xs text-[var(--ordium-subtle)]">{t('team.read_only', 'لديك صلاحية العرض فقط.')}</p> : (<>
    <Button variant="outline" size="sm" isLoading={isUpdatingOutcome} onClick={() => handleOutcome('legitimate', undefined, t('dashboard.outcome.delivered', 'سُلِّمت'))}>{t('dashboard.outcome.mark_delivered', 'سُلِّمت للزبون')}</Button>
    <Button variant="outline" size="sm" isLoading={isUpdatingOutcome} onClick={() => handleOutcome('return_abusive', 'customer_refused', t('dashboard.outcome.refused', 'رفض الاستلام'))}>{t('dashboard.outcome.mark_refused', 'رفض الزبون الاستلام')}</Button>
    <Button variant="outline" size="sm" isLoading={isUpdatingOutcome} onClick={() => handleOutcome('return_abusive', 'other', t('dashboard.outcome.returned', 'أُرجعت'))}>{t('dashboard.outcome.mark_returned', 'أُرجعت لسبب آخر')}</Button>
  </>);
  const outcomeTag = (() => {
    const outcomeStyles: Record<string, string> = {
      chargeback: 'bg-[var(--ordium-danger)]/20 text-[var(--ordium-danger)]',
      cancelled_fraud: 'bg-[var(--ordium-danger)]/20 text-[var(--ordium-danger)]',
      legitimate: 'bg-[var(--ordium-success)]/20 text-[var(--ordium-success)]',
      false_positive: 'bg-[var(--ordium-warning)]/20 text-[var(--ordium-warning)]',
      return_abusive: 'bg-[var(--ordium-warning)]/20 text-[var(--ordium-warning)]',
    };
    const outcomeLabels: Record<string, string> = {
      chargeback: t('dashboard.outcome.cancelled', 'أُلغيت'),
      cancelled_fraud: t('dashboard.outcome.cancelled', 'أُلغيت'),
      legitimate: t('dashboard.outcome.delivered', 'سُلِّمت'),
      false_positive: t('dashboard.outcome.returned', 'أُرجعت'),
      return_abusive: t('dashboard.outcome.returned', 'أُرجعت'),
    };
    return { style: outcomeStyles[order.outcome] || 'bg-white/5 text-[var(--ordium-muted)]', label: outcomeLabels[order.outcome] || t('dashboard.outcome.pending', 'لم تُسجَّل بعد') };
  })();
  // When the courier already reported the parcel's fate, the manual buttons become an override, not the main path.
  const carrierReportedFinal = shipment?.status === 'delivered' || shipment?.status === 'returned';
  const latestCourierStatus = shipment ? (shipment.carrier_timeline?.length ? shipment.carrier_timeline[shipment.carrier_timeline.length - 1].status : shipment.carrier_status) || null : null;
  // "Next order" appears once, in the sticky action bar, under the same conditions as before.
  const showNextAfterSave = Boolean(onNext && savedContact && ((!confirmationLoading && !pendingContact) || pendingContact?.orderId === order.id));

  const tabs = [
    { id: 'overview' as const, label: t('dashboard.orders.tab_entity', 'ملخص الطلب') },
    { id: 'signals' as const, label: t('dashboard.orders.tab_signals', 'مؤشرات المخاطر'), count: order.risk?.signals?.length || 0 },
    { id: 'timeline' as const, label: t('dashboard.orders.tab_timeline', 'سجل النشاط') },
  ];
  // Arrow keys move between tabs (roving focus), Home/End jump to the ends; RTL reverses left/right.
  const onTabKeyDown = (event: React.KeyboardEvent<HTMLButtonElement>, index: number) => {
    const rtl = document.documentElement.dir === 'rtl';
    const step = event.key === 'ArrowRight' ? (rtl ? -1 : 1) : event.key === 'ArrowLeft' ? (rtl ? 1 : -1) : 0;
    const nextIndex = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : step ? (index + step + tabs.length) % tabs.length : -1;
    if (nextIndex < 0) return;
    event.preventDefault();
    setActiveTab(tabs[nextIndex].id);
    (event.currentTarget.parentElement?.children[nextIndex] as HTMLElement | undefined)?.focus();
  };
  const severityLabel = (severity: string) => t(`dashboard.orders.severity.${severity}`, ({ critical: 'حرج', high: 'مرتفع', medium: 'متوسط', low: 'منخفض' } as Record<string, string>)[severity] || severity);
  const severityTone = (severity: string) => severity === 'critical' ? 'var(--ordium-danger)' : severity === 'high' || severity === 'medium' ? 'var(--ordium-warning)' : 'var(--ordium-signal)';
  const statusTone = confirmationStatus === 'confirmed' ? 'bg-[var(--ordium-success)]/15 text-[var(--ordium-success)]' : confirmationStatus === 'cancelled' ? 'bg-[var(--ordium-danger)]/15 text-[var(--ordium-danger)]' : 'bg-white/5 text-[var(--ordium-muted)]';
  const statusLabel = confirmationStatus === 'pending' ? t('dashboard.confirmation.status.pending', 'بانتظار التأكيد') : confirmationLabel(confirmationStatus as OrderConfirmationAttempt['outcome']);

  return (
    <Drawer isOpen={isOpen} onClose={handleClose} title={`${t('dashboard.orders.drawer_title', 'الطلبية')} ${order.order_number}`} width="xl">
      {/* One compact row under the title: queue position and moves, plus the shortcuts hint (desktop only). */}
      <div className={`${onPrevious || onNext ? 'flex' : 'hidden md:flex'} items-center justify-between gap-2`}>
        {(onPrevious || onNext) ? (
          <nav className="flex min-w-0 items-center gap-1" aria-label={t('dashboard.orders.queue_nav', 'التنقل بين الطلبيات')}>
            <Button variant="ghost" size="sm" disabled={!onPrevious} onClick={goPrevious} leftIcon={<ChevronRight className="w-4 h-4 ltr:-scale-x-100" aria-hidden="true" />}>{t('dashboard.orders.previous_order', 'السابقة')}</Button>
            {positionLabel && <span className="px-1 text-sm text-[var(--ordium-subtle)] tabular-nums" dir="ltr">{positionLabel}</span>}
            <Button variant="ghost" size="sm" disabled={!onNext} onClick={goNext} rightIcon={<ChevronLeft className="w-4 h-4 ltr:-scale-x-100" aria-hidden="true" />}>{t('dashboard.orders.next_order', 'التالية')}</Button>
          </nav>
        ) : <span />}
        {/* Phones have no keyboard: the hint is for desktop staff only. */}
        <button type="button" onClick={() => setShortcutsOpen(open => !open)} aria-expanded={shortcutsOpen} aria-controls="order-shortcuts" aria-label={t('dashboard.shortcuts.toggle', 'اختصارات لوحة المفاتيح')} title={t('dashboard.shortcuts.toggle', 'اختصارات لوحة المفاتيح')} className="hidden md:inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center rounded-lg text-[var(--ordium-subtle)] hover:bg-white/5 hover:text-white focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]">
          <kbd className="rounded border border-white/15 px-1.5 font-mono text-xs" dir="ltr">?</kbd>
        </button>
      </div>

      {/* Undo window for the last contact outcome. Stays visible while the agent moves on to the next order. */}
      {pendingContact && (
        <div role="status" className="relative overflow-hidden rounded-xl border border-[var(--ordium-signal)]/25 bg-[var(--ordium-signal)]/[0.06] px-4 py-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-sm text-white">
              {t('dashboard.confirmation.undo_pending', 'سيُسجَّل «{outcome}» للطلبية {order}').replace('{outcome}', confirmationLabel(pendingContact.outcome)).replace('{order}', pendingContact.orderNumber)}
            </span>
            <button type="button" onClick={undoPending} className="inline-flex min-h-11 items-center gap-1.5 px-2 text-sm font-semibold text-[var(--ordium-signal)] hover:underline underline-offset-4">
              <Undo2 className="w-4 h-4" aria-hidden="true" />{t('dashboard.confirmation.undo', 'تراجع')}
              {shortcutsEnabled && <kbd className="hidden md:inline-block rounded border border-white/15 px-1.5 font-mono text-xs text-[var(--ordium-muted)]" dir="ltr">U</kbd>}
            </button>
          </div>
          <span key={pendingContact.timer} aria-hidden="true" className="ordium-undo-progress absolute bottom-0 start-0 h-0.5 bg-[var(--ordium-signal)]/60" style={{ animationDuration: `${UNDO_WINDOW_MS}ms` }} />
        </div>
      )}
      {commitError && <p className="text-sm text-[var(--ordium-danger)]" role="alert">{commitError}</p>}
      {readOnly && readOnlyReason && (
        <div role="status" className="rounded-xl border border-[var(--ordium-warning)]/25 bg-[var(--ordium-warning)]/[0.08] px-4 py-3 space-y-0.5">
          <p className="text-sm font-semibold text-[var(--ordium-text)]">{readOnlyReason}</p>
          <p className="text-[13px] text-[var(--ordium-muted)]">{t('dashboard.confirmation.queue.read_only_note', 'للاطلاع فقط: لا يمكنك الاتصال أو تسجيل نتيجة لهذه الطلبية الآن.')}</p>
        </div>
      )}

      {shortcutsOpen && (
        <div className="hidden md:block">
          <div id="order-shortcuts" className="space-y-3 rounded-xl border border-white/10 bg-[var(--ordium-canvas)] p-3 text-xs">
            {shortcutsEnabled && (
              <dl className="grid grid-cols-2 gap-x-6 gap-y-1.5">
                {([
                  ['J', t('dashboard.shortcuts.next', 'الطلبية التالية')],
                  ['K', t('dashboard.shortcuts.previous', 'الطلبية السابقة')],
                  ['C', t('dashboard.confirmation.confirmed', 'تم التأكيد')],
                  ['N', t('dashboard.confirmation.no_answer', 'لم يرد')],
                  ['R', t('dashboard.confirmation.callback', 'معاودة الاتصال')],
                  ['U', t('dashboard.shortcuts.undo', 'تراجع عن آخر نتيجة')],
                  ['X', t('dashboard.shortcuts.cancel', 'إلغاء الطلب (مع تأكيد)')],
                  ['Esc', t('dashboard.shortcuts.close', 'إغلاق')],
                ] as const).map(([key, label]) => (
                  <div key={key} className="flex items-center justify-between gap-3">
                    <dt className="text-[var(--ordium-muted)]">{label}</dt>
                    <dd><kbd className="inline-block min-w-7 rounded border border-white/15 bg-white/[0.04] px-1.5 py-0.5 text-center font-mono text-white" dir="ltr">{key}</kbd></dd>
                  </div>
                ))}
              </dl>
            )}
            <label className="flex min-h-11 cursor-pointer items-center gap-2 text-[var(--ordium-muted)]">
              <input type="checkbox" checked={shortcutsEnabled} onChange={toggleShortcuts} className="h-4 w-4 accent-[var(--ordium-accent)]" />
              {t('dashboard.shortcuts.enabled', 'تفعيل الاختصارات بحرف واحد')}
            </label>
          </div>
        </div>
      )}

      {/* Top banner: score, decision, amount. Technical detail lives in its own section below. */}
      <div className="p-4 rounded-xl bg-[var(--ordium-canvas)] border border-white/10 flex flex-wrap items-center justify-between gap-4 text-start">
        <div className="flex items-center gap-4">
          <RiskScoreGauge score={order.risk?.score || 0} decision={order.risk?.decision} size="md" />
          <div>
            <div className="flex items-center gap-2 mb-1">
              <span className="text-xs text-[var(--ordium-muted)]">{t('dashboard.orders.decision_label', 'القرار')}:</span>
              <RiskBadge decision={order.risk?.decision} size="md" />
              {order.edited_after_scoring && <EditedAfterScoringBadge />}
            </div>
            <div className="text-lg font-bold text-white tabular-nums" dir="ltr">
              {order.amount.toLocaleString(language === 'ar' ? 'ar-DZ' : language === 'fr' ? 'fr-DZ' : 'en-GB', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} {order.currency}
            </div>
          </div>
        </div>
      </div>

      {/* Tabs */}
      <div role="tablist" aria-label={t('dashboard.orders.drawer_sections', 'أقسام الطلبية')} className="flex border-b border-white/10 text-sm">
        {tabs.map((tab, index) => {
          const selected = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              id={`order-tab-${tab.id}`}
              aria-selected={selected}
              aria-controls={`order-panel-${tab.id}`}
              tabIndex={selected ? 0 : -1}
              onClick={() => setActiveTab(tab.id)}
              onKeyDown={event => onTabKeyDown(event, index)}
              className={`-mb-px inline-flex min-h-11 items-center gap-1.5 px-3 font-semibold transition-colors border-b-2 ${selected ? 'text-[var(--ordium-signal)] border-[var(--ordium-signal)]' : 'text-[var(--ordium-muted)] border-transparent hover:text-white'}`}
            >
              {tab.label}
              {tab.count !== undefined && <span className="min-w-5 h-5 px-1 rounded-full bg-white/10 inline-flex items-center justify-center text-xs tabular-nums">{tab.count}</span>}
            </button>
          );
        })}
      </div>

      {/* Tab: Overview, in working order: why → who and where → contact → after delivery → technical. */}
      {activeTab === 'overview' && (
        <div role="tabpanel" id="order-panel-overview" aria-labelledby="order-tab-overview" className="space-y-4 text-start">
          {/* Why this decision: the reasons come before any action. */}
          <section className="p-4 rounded-xl bg-[var(--ordium-canvas)]/80 border border-white/5 space-y-2" aria-labelledby="drawer-reasons-title">
            <h3 id="drawer-reasons-title" className="text-sm font-semibold text-white">{t('dashboard.orders.reasons_title', 'لماذا هذا القرار')}</h3>
            {(order.risk?.events?.filter(e => e.type !== AI_REVIEW_EVENT).length ?? 0) === 0 ? (
              <p className="text-sm text-[var(--ordium-muted)]">{t('dashboard.orders.no_reasons', 'لم تظهر أي إشارة خطر لهذه الطلبية.')}</p>
            ) : (
              <ul className="space-y-1.5">
                {[...(order.risk?.events ?? [])].filter(e => e.type !== AI_REVIEW_EVENT).sort((a, b) => Number(MERCHANT_LIST_SIGNALS.has(b.type)) - Number(MERCHANT_LIST_SIGNALS.has(a.type)) || (b.scoreImpact ?? 0) - (a.scoreImpact ?? 0)).slice(0, 4).map(event => (
                  <li key={event.id} className="flex items-center justify-between gap-3 text-sm">
                    <span className="text-[var(--ordium-text)]">{riskSignalLabel(event.type, language)}</span>
                    {(() => { const impact = event.scoreImpact ?? 0; return <span className={`shrink-0 tabular-nums ${impact < 0 ? 'text-[var(--ordium-success)]' : 'text-[var(--ordium-warning)]'}`} dir="ltr">{impact < 0 ? `−${Math.abs(impact)}` : `+${impact}`}</span>; })()}
                  </li>
                ))}
              </ul>
            )}
            {(() => {
              const ai = order.risk?.events?.find(e => e.type === AI_REVIEW_EVENT);
              if (!ai) return null;
              const m = (ai.metadata ?? {}) as Record<string, any>;
              const active = m.mode === 'active';
              const reasons: string[] = Array.isArray(m.reasons) ? m.reasons.filter((r: unknown) => typeof r === 'string' && r) : [];
              const decisionFallback: Record<string, string> = { allow: 'قبول', review: 'مراجعة', reject: 'رفض' };
              const actionFallback: Record<string, string> = { accept: 'قبول', confirm_by_call: 'اتصال للتأكيد', stop_desk_only: 'توصيل لمكتب فقط', hold: 'تعليق', reject: 'رفض' };
              const decision = m.decision ? t(`dashboard.orders.ai.decision_${m.decision}`, decisionFallback[m.decision] ?? String(m.decision)) : null;
              const action = m.action ? t(`dashboard.orders.ai.action_${m.action}`, actionFallback[m.action] ?? String(m.action)) : null;
              const confidence = typeof m.confidence === 'number' ? `${Math.round(m.confidence * 100)}%` : null;
              return (
                <details className="group/ai mt-3 pt-3 border-t border-white/5 text-sm" role="group" aria-labelledby="drawer-ai-title">
                  {/* One line by default: the agent's path stays clear; the full opinion is one tap away. */}
                  <summary className="flex min-h-11 cursor-pointer list-none items-center justify-between gap-3 rounded-lg focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]">
                    <span className="min-w-0 truncate">
                      <h4 id="drawer-ai-title" className="inline font-semibold text-[var(--ordium-signal)]">{t('dashboard.orders.ai.title', 'رأي الذكاء الاصطناعي')}</h4>
                      {(decision || confidence) && <span className="text-[var(--ordium-text)]">: {[decision, confidence].filter(Boolean).join(' · ')}</span>}
                    </span>
                    <ChevronDown className="w-4 h-4 shrink-0 text-[var(--ordium-muted)] transition-transform duration-200 motion-reduce:transition-none group-open/ai:rotate-180" aria-hidden="true" />
                  </summary>
                  <div className="space-y-2 pt-1">
                  <div className="flex items-center justify-end gap-3">
                    <span className="text-xs text-[var(--ordium-muted)]">{active ? t('dashboard.orders.ai.status_active', 'القرار النهائي') : t('dashboard.orders.ai.status_shadow', 'رأي استشاري، لم يغيّر القرار')}</span>
                  </div>
                  {typeof m.rules_score === 'number' && typeof m.final_score === 'number' && (
                    <p className="text-[var(--ordium-text)]">
                      {decision && <span className="font-semibold">{decision} · </span>}
                      <span className="tabular-nums">{t('dashboard.orders.ai.scores', 'القواعد: {rules} ← الذكاء الاصطناعي: {ai}').replace('{rules}', String(m.rules_score)).replace('{ai}', String(m.final_score))}</span>
                    </p>
                  )}
                  {(action || confidence) && (
                    <dl className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
                      {action && <div className="flex gap-1.5"><dt className="text-[var(--ordium-muted)]">{t('dashboard.orders.ai.action', 'الإجراء المقترح')}:</dt><dd className="font-semibold text-white">{action}</dd></div>}
                      {confidence && <div className="flex gap-1.5"><dt className="text-[var(--ordium-muted)]">{t('dashboard.orders.ai.confidence', 'الثقة')}:</dt><dd className="font-semibold text-white tabular-nums">{confidence}</dd></div>}
                    </dl>
                  )}
                  {reasons.length > 0 && (
                    <ul className="list-disc ps-5 space-y-1 text-[var(--ordium-text)]" aria-label={t('dashboard.orders.ai.reasons', 'الأسباب')}>
                      {reasons.map((r, i) => <li key={i} dir="auto">{r}</li>)}
                    </ul>
                  )}
                  </div>
                </details>
              );
            })()}
          </section>

          {/* Customer and delivery address: what the agent reads out on the call. */}
          <section className="p-4 rounded-xl bg-[var(--ordium-canvas)]/80 border border-white/5 space-y-3 text-sm" aria-labelledby="drawer-customer-title">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 id="drawer-customer-title" className="text-sm font-semibold text-white flex items-center gap-2">
                <User className="w-4 h-4 text-[var(--ordium-signal)]" aria-hidden="true" />
                <span>{t('dashboard.orders.customer_device', 'معلومات العميل')}</span>
              </h3>
              {canEdit && !editOpen && (
                <button type="button" onClick={openEdit} className="inline-flex min-h-11 items-center gap-1.5 rounded-lg px-2 text-sm font-semibold text-[var(--ordium-signal)] hover:underline underline-offset-4 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]">
                  <Pencil className="w-4 h-4" aria-hidden="true" />{t('dashboard.confirmation.edit.edit', 'تعديل')}
                </button>
              )}
            </div>
            {editOpen && canEdit ? (
              <OrderEditForm
                key={`${order.id}-${edited?.version ?? 0}`}
                order={order}
                baseTotal={editBase?.id === order.id ? editBase.total : order.amount}
                layout="drawer"
                savedFlags={edited && edited.order.id === order.id ? edited.flags : null}
                lockedReason={editLocked}
                onSaved={onEditSaved}
                onDirtyChange={onEditDirty}
                onClose={() => setEditOpen(false)}
              />
            ) : (<>
            <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <dt className="text-xs text-[var(--ordium-muted)]">{t('dashboard.orders.customer', 'الاسم')}</dt>
                <dd className="text-white font-medium">{order.customer.name}</dd>
              </div>
              <div>
                <dt className="text-xs text-[var(--ordium-muted)]">{t('dashboard.orders.phone', 'الهاتف')}</dt>
                <dd className="flex flex-wrap items-center gap-1 text-white font-medium tabular-nums">
                  <span dir="ltr" className="me-1">{order.customer.phone || '—'}</span>
                  {/* The only place the number is shown; its actions record the attempt like the confirmation buttons below. */}
                  {callUrl && !readOnly && <a href={callUrl} onClick={() => void recordConfirmation('contact_started')} aria-label={t('dashboard.confirmation.call', 'اتصال يدوي')} title={t('dashboard.confirmation.call', 'اتصال يدوي')} className="inline-flex min-h-11 min-w-11 items-center justify-center rounded-lg border border-white/10 text-[var(--ordium-signal)] hover:bg-white/5 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]"><PhoneCall className="w-4 h-4" aria-hidden="true" /></a>}
                  {whatsappUrl && !readOnly && <button type="button" onClick={() => void sendWhatsAppConfirmation()} disabled={sendState === 'sending'} aria-label={t('dashboard.confirmation.send_whatsapp', 'إرسال التأكيد عبر واتساب')} title={t('dashboard.confirmation.send_whatsapp', 'إرسال التأكيد عبر واتساب')} className="inline-flex min-h-11 min-w-11 items-center justify-center rounded-lg border border-white/10 text-[var(--ordium-success)] hover:bg-white/5 disabled:opacity-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]"><MessageCircle className="w-4 h-4" aria-hidden="true" /></button>}
                </dd>
              </div>
              {order.source && (
                <div>
                  <dt className="text-xs text-[var(--ordium-muted)]">{t('dashboard.orders.source_label', 'المصدر')}</dt>
                  <dd className="text-white font-medium">{t(`dashboard.orders.sources.${order.source}`, order.source)}</dd>
                </div>
              )}
              {addressLine && (
                <div className="sm:col-span-2">
                  <dt className="text-xs text-[var(--ordium-muted)] flex items-center gap-1.5"><MapPin className="w-3.5 h-3.5" aria-hidden="true" />{t('dashboard.orders.delivery_place', 'مكان التوصيل')}</dt>
                  <dd className="text-white font-medium">{addressLine}</dd>
                </div>
              )}
            </dl>
            {access.has('settings.manage') && !readOnly && <PhoneListControl phone={order.customer.phone} />}
            </>)}
          </section>

          {/* Order confirmation — WhatsApp is a platform-managed Ordium service */}
          <div className="p-4 rounded-xl bg-[var(--ordium-canvas)]/80 border border-[var(--ordium-signal)]/20 space-y-3 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-semibold text-white flex items-center gap-2"><PackageCheck className="w-4 h-4 text-[var(--ordium-signal)]" aria-hidden="true" />{t('dashboard.confirmation.title', 'تأكيد الطلب')}</h3>
              <span className={`rounded-full px-2 py-1 text-xs font-bold ${statusTone}`}>{statusLabel}</span>
            </div>

            {automaticStatus && (() => {
              const steps = ['queued', 'sent', 'delivered', 'read', 'replied'] as const;
              const reached: Record<string, boolean> = {
                queued: true,
                sent: !!automaticStatus.sent_at || ['sent', 'delivered', 'read', 'replied'].includes(automaticStatus.status),
                delivered: !!automaticStatus.delivered_at || ['delivered', 'read', 'replied'].includes(automaticStatus.status),
                read: !!automaticStatus.read_at || ['read', 'replied'].includes(automaticStatus.status),
                replied: !!automaticStatus.replied_at || automaticStatus.status === 'replied',
              };
              const stepLabels: Record<string, string> = {
                queued: t('dashboard.confirmation.auto.step_queued', 'في الانتظار'),
                sent: t('dashboard.confirmation.auto.step_sent', 'أُرسلت'),
                delivered: t('dashboard.confirmation.auto.step_delivered', 'وصلت'),
                read: t('dashboard.confirmation.auto.step_read', 'قُرئت'),
                replied: t('dashboard.confirmation.auto.step_replied', 'ردّ العميل'),
              };
              const replyLabels: Record<string, string> = {
                confirmed: t('dashboard.confirmation.auto.reply_confirmed', 'أكّد الطلب'),
                cancelled: t('dashboard.confirmation.auto.reply_cancelled', 'ألغى الطلب'),
                needs_review: t('dashboard.confirmation.auto.reply_needs_review', 'يتطلب المراجعة'),
                no_answer: t('dashboard.confirmation.auto.reply_no_answer', 'لم يرد'),
              };
              const terminal = automaticStatus.failed || automaticStatus.status === 'failed'
                ? { text: t('dashboard.confirmation.auto.failed', 'فشل إرسال الرسالة التلقائية'), cls: 'text-[var(--ordium-danger)]' }
                : automaticStatus.status === 'expired'
                  ? { text: t('dashboard.confirmation.auto.expired', 'انتهت المهلة دون رد من العميل'), cls: 'text-[var(--ordium-warning)]' }
                  : automaticStatus.status === 'simulated'
                    ? { text: t('dashboard.confirmation.auto.simulated', 'وضع الاختبار (TEST) — لم تُرسل الرسالة فعليًا'), cls: 'text-[var(--ordium-warning)]' }
                    : null;
              return (
                <div className="rounded-lg border border-[var(--ordium-success)]/20 bg-[var(--ordium-success)]/5 p-3 space-y-2" role="status" aria-label={t('dashboard.confirmation.auto.title', 'التأكيد التلقائي عبر واتساب')}>
                  <div className="flex items-center gap-2 font-semibold text-[var(--ordium-success)]"><MessageCircle className="w-3.5 h-3.5" aria-hidden="true" />{t('dashboard.confirmation.auto.title', 'التأكيد التلقائي عبر واتساب')}</div>
                  {terminal ? (
                    <div className={`flex items-center gap-1.5 ${terminal.cls}`}><AlertTriangle className="w-3.5 h-3.5" aria-hidden="true" />{terminal.text}</div>
                  ) : (
                    <ol className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
                      {steps.map((step, i) => (
                        <li key={step} className={`inline-flex items-center gap-1 ${reached[step] ? 'text-[var(--ordium-success)]' : 'text-[var(--ordium-subtle)]'}`}>
                          {i > 0 && <ChevronRight aria-hidden="true" className="w-3 h-3 text-[var(--ordium-subtle)] rtl:-scale-x-100" />}
                          {reached[step] && <CheckCircle2 className="w-3 h-3" aria-hidden="true" />}
                          {stepLabels[step]}
                          {step === 'replied' && reached.replied && automaticStatus.reply_outcome && <span className="text-white">({replyLabels[automaticStatus.reply_outcome] || automaticStatus.reply_outcome})</span>}
                        </li>
                      ))}
                    </ol>
                  )}
                </div>
              );
            })()}

            {/* Channel */}
            <div className="inline-flex rounded-lg border border-white/10 bg-[var(--ordium-surface)] p-0.5" role="group" aria-label={t('dashboard.confirmation.channel', 'قناة التأكيد')}>
              {([['whatsapp', <MessageCircle key="wa" className="w-3.5 h-3.5" aria-hidden="true" />, t('dashboard.confirmation.channel_whatsapp', 'واتساب')], ['manual_call', <PhoneCall key="call" className="w-3.5 h-3.5" aria-hidden="true" />, t('dashboard.confirmation.channel_call', 'اتصال يدوي')]] as const).map(([value, icon, label]) => (
                <button key={value} type="button" onClick={() => setContactChannel(value)} aria-pressed={contactChannel === value} className={`inline-flex min-h-10 items-center gap-1.5 rounded-md px-3 text-sm font-semibold transition-colors ${contactChannel === value ? 'bg-[var(--ordium-accent)]/20 text-white' : 'text-[var(--ordium-muted)] hover:text-white'}`}>{icon}{label}</button>
              ))}
            </div>

            {contactChannel === 'whatsapp' && (
              <>
                {/* Platform-managed WhatsApp availability */}
                <div className="flex items-center gap-2 rounded-lg border border-[var(--ordium-success)]/20 bg-[var(--ordium-success)]/[0.06] px-3 py-2">
                  <BadgeCheck className="w-3.5 h-3.5 text-[var(--ordium-success)] shrink-0" aria-hidden="true" />
                  <span className="text-[var(--ordium-success)] leading-relaxed">{t('dashboard.confirmation.whatsapp_service', 'واتساب خدمة مُدارة من ORDIUM — متاحة دون ربط أي حساب.')}</span>
                </div>

                {!templatesOpen ? (
                  <button type="button" onClick={() => setTemplatesOpen(true)} className="min-h-11 text-sm text-[var(--ordium-signal)] hover:underline underline-offset-4 text-start">{t('dashboard.confirmation.edit_message', 'اختيار نص الرسالة ومعاينتها')}</button>
                ) : (<>
                {/* Template picker */}
                <div className="space-y-1.5">
                  <div className="text-[var(--ordium-muted)]">{t('dashboard.confirmation.template_label', 'نموذج الرسالة')}</div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5">
                    {CONFIRMATION_TEMPLATES.map(template => {
                      const isSelected = template.id === selectedTemplate.id;
                      const isDefault = template.id === getDefaultTemplateId();
                      return (
                        <div key={template.id} className={`flex items-center rounded-lg border transition-colors ${isSelected ? 'border-[var(--ordium-signal)]/40 bg-[var(--ordium-signal)]/[0.06]' : 'border-white/10 bg-white/[0.02] hover:bg-white/[0.05]'}`}>
                          <button type="button" onClick={() => { setSelectedTemplateId(template.id); setSendState('idle'); }} aria-pressed={isSelected} className={`flex-1 min-h-11 px-3 py-2 text-start text-xs font-semibold transition-colors ${isSelected ? 'text-white' : 'text-[var(--ordium-muted)] hover:text-white'}`}>
                            {t(`dashboard.confirmation.template_name.${template.id}`, template.id)}
                            {isDefault && <span className="block mt-0.5 text-xs font-normal text-[var(--ordium-success)]">{t('dashboard.confirmation.template_default', 'افتراضي')}</span>}
                          </button>
                          {!isDefault && (
                            <button
                              type="button"
                              onClick={() => setDefaultTemplateId(template.id)}
                              title={t('dashboard.confirmation.template_set_default', 'تعيين كافتراضي')}
                              aria-label={t('dashboard.confirmation.template_set_default', 'تعيين كافتراضي')}
                              className="self-stretch inline-flex min-w-11 items-center justify-center text-[var(--ordium-subtle)] hover:text-[var(--ordium-signal)] transition-colors"
                            >
                              <CheckCircle2 className="w-4 h-4" aria-hidden="true" />
                            </button>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </div>

                {/* WhatsApp-style preview */}
                <div className="rounded-xl border border-white/10 overflow-hidden">
                  <div className="px-3 py-2 bg-[var(--ordium-surface-raised)] border-b border-white/10 flex items-center gap-2">
                    <MessageCircle className="w-3.5 h-3.5 text-[var(--ordium-success)]" aria-hidden="true" />
                    <span className="text-white font-semibold">{order.customer.name}</span>
                  </div>
                  <div className="p-3 bg-[#0B141A] space-y-2 bg-[radial-gradient(circle_at_20%_10%,rgba(34,211,238,0.04),transparent_50%)]">
                    <div className="max-w-[85%] rounded-xl rounded-se-none px-3 py-2 bg-[#005C4B] text-white text-xs leading-relaxed whitespace-pre-wrap shadow ms-auto">
                      {renderedMessage}
                      <span className="block text-end text-xs text-white/50 mt-1" dir="ltr">{new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })} ✓✓</span>
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {[t('dashboard.confirmation.preview_reply_confirm', 'تأكيد الطلب'), t('dashboard.confirmation.preview_reply_cancel', 'إلغاء')].map(reply => (
                        <span key={reply} className="rounded-full border border-[var(--ordium-signal)]/30 text-[var(--ordium-signal)] px-2.5 py-1 text-xs font-semibold">{reply}</span>
                      ))}
                    </div>
                    <div className="text-xs text-[var(--ordium-subtle)]">{t('dashboard.confirmation.preview_hint', 'معاينة — أزرار الرد تظهر لدى العميل داخل واتساب.')}</div>
                  </div>
                </div>

                </>)}
                {/* Send: the first step of a WhatsApp confirmation, so it reads as a secondary action next to the outcome buttons below. */}
                {!readOnly && <div className="flex flex-wrap items-center gap-2">
                  {whatsappUrl ? (
                    <Button
                      variant="secondary"
                      size="md"
                      isLoading={sendState === 'sending'}
                      onClick={() => void sendWhatsAppConfirmation()}
                      leftIcon={<Send className="w-4 h-4" aria-hidden="true" />}
                    >
                      {t('dashboard.confirmation.send_whatsapp', 'إرسال التأكيد عبر واتساب')}
                    </Button>
                  ) : (
                    <span className="text-[var(--ordium-warning)]">{t('dashboard.confirmation.phone_missing', 'رقم الهاتف غير صالح للتواصل')}</span>
                  )}
                  {sendState === 'sent' && <span className="inline-flex items-center gap-1.5 text-[var(--ordium-success)]" role="status"><CheckCircle2 className="w-3.5 h-3.5" aria-hidden="true" />{t('dashboard.confirmation.sent', 'تم تسجيل المحاولة وفتح واتساب')}</span>}
                  {sendState === 'error' && <span className="inline-flex items-center gap-1.5 text-[var(--ordium-danger)]" role="alert"><AlertTriangle className="w-3.5 h-3.5" aria-hidden="true" />{t('dashboard.confirmation.send_error', 'تعذر إرسال التأكيد')}</span>}
                </div>}
              </>
            )}

            {contactChannel === 'manual_call' && !readOnly && (
              <div className="flex flex-wrap items-center gap-2">
                {callUrl ? (
                  <a href={callUrl} onClick={() => void recordConfirmation('contact_started')} className="inline-flex min-h-11 items-center gap-2 rounded-lg border border-white/15 px-4 text-sm font-semibold text-white hover:bg-white/5"><PhoneCall className="w-4 h-4" aria-hidden="true" />{t('dashboard.confirmation.call', 'اتصال يدوي')}</a>
                ) : (
                  <span className="text-[var(--ordium-warning)]">{t('dashboard.confirmation.phone_missing', 'رقم الهاتف غير صالح للتواصل')}</span>
                )}
              </div>
            )}

            <div className="rounded-lg bg-white/[0.03] p-3 space-y-1">
              <div className="text-[var(--ordium-muted)]">{t('dashboard.confirmation.products', 'المنتجات')}</div>
              <div className="text-sm text-white font-medium">{productSummary}</div>
            </div>
            <textarea aria-label={t('dashboard.confirmation.note_placeholder', 'ملاحظة اختيارية عن التواصل')} value={confirmationNote} onChange={e => setConfirmationNote(e.target.value)} rows={2} maxLength={1000} placeholder={t('dashboard.confirmation.note_placeholder', 'ملاحظة اختيارية عن التواصل')} className="w-full rounded-lg border border-white/10 bg-[var(--ordium-surface)] p-3 text-sm text-white placeholder-[var(--ordium-subtle)] outline-none focus:border-[var(--ordium-signal)]" />
            {savedContact && !confirmationLoading && !pendingContact && (
              <div className="flex flex-wrap items-center gap-3 rounded-lg bg-white/[0.04] p-3" role="status">
                <span className="inline-flex items-center gap-1.5 text-sm text-[var(--ordium-success)]"><CheckCircle2 className="w-4 h-4" aria-hidden="true" />{t('dashboard.confirmation.saved_line', 'سُجّلت نتيجة التواصل.')}</span>
              </div>
            )}
            {confirmationError && <p className="text-[var(--ordium-danger)]" role="alert">{confirmationError}</p>}
            {confirmationLoading && <p className="text-[var(--ordium-muted)] flex items-center gap-2"><Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />{t('dashboard.confirmation.saving', 'جارٍ حفظ سجل التواصل...')}</p>}
            {confirmationAttempts.length > 0 && (
              <details className="group/attempts border-t border-white/10 pt-2">
                <summary className="flex min-h-11 cursor-pointer list-none items-center justify-between gap-2 rounded-lg text-[var(--ordium-muted)] hover:text-white focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]">
                  <span className="min-w-0 truncate">
                    {t('dashboard.confirmation.recent_activity', 'آخر محاولات التواصل')}
                    <span className="ms-2 inline-flex items-center rounded-full bg-white/5 px-2 py-0.5 text-[var(--ordium-text)]">{confirmationLabel(confirmationAttempts[0].outcome)}{confirmationAttempts.length > 1 && <span className="ms-1 tabular-nums text-[var(--ordium-subtle)]" dir="ltr">+{Math.min(confirmationAttempts.length, 3) - 1}</span>}</span>
                  </span>
                  <ChevronDown className="w-4 h-4 shrink-0 transition-transform duration-200 motion-reduce:transition-none group-open/attempts:rotate-180" aria-hidden="true" />
                </summary>
                <div className="space-y-2 pt-1">{confirmationAttempts.slice(0, 3).map(item => <div key={item.id} className="flex flex-wrap justify-between gap-2 text-xs"><span className="text-white">{confirmationLabel(item.outcome)} · {item.channel === 'whatsapp' ? t('dashboard.confirmation.channel_whatsapp', 'واتساب') : t('dashboard.confirmation.manual_call', 'اتصال يدوي')}</span><span className="text-[var(--ordium-subtle)] tabular-nums" dir="ltr">{new Date(item.created_at).toLocaleString(language === 'ar' ? 'ar-DZ' : language === 'fr' ? 'fr-DZ' : 'en-GB')}</span></div>)}</div>
              </details>
            )}
          </div>

          {/* The order's parcel, when one exists: what the courier last reported. */}
          {shipment && (
            <section className="p-4 rounded-xl bg-[var(--ordium-canvas)]/80 border border-white/5 space-y-3 text-sm" aria-labelledby="drawer-shipment-title">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 id="drawer-shipment-title" className="text-sm font-semibold text-white flex items-center gap-2"><Truck className="w-4 h-4 text-[var(--ordium-signal)]" aria-hidden="true" />{t('shipping.drawer.title', 'الشحنة')}</h3>
                <ShipmentStatusBadge status={shipment.status} />
              </div>
              <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <dt className="text-xs text-[var(--ordium-muted)]">{t('shipping.drawer.fact_carrier', 'شركة التوصيل')}</dt>
                  <dd className="text-white font-medium" dir="auto">{shipment.carrier_name || shipment.carrier_code || '—'}</dd>
                </div>
                <div>
                  <dt className="text-xs text-[var(--ordium-muted)]">{t('shipping.drawer.fact_tracking', 'رقم التتبع')}</dt>
                  <dd className="text-white font-mono" dir="ltr">{shipment.tracking_number || '—'}</dd>
                </div>
                {(latestCourierStatus || shipment.carrier_station) && (
                  <div className="sm:col-span-2">
                    <dt className="text-xs text-[var(--ordium-muted)]">{t('dashboard.orders.shipment.courier_latest', 'آخر ما أبلغت به الشركة')}</dt>
                    <dd className="text-white font-medium" dir="auto">{[latestCourierStatus, shipment.carrier_station].filter(Boolean).join(' · ')}</dd>
                  </div>
                )}
                {shipment.payment_stage && (
                  <div>
                    <dt className="text-xs text-[var(--ordium-muted)]">{t('dashboard.orders.shipment.payment_stage', 'مرحلة المال')}</dt>
                    <dd className="text-white font-medium">{t(`dashboard.orders.shipment.payment_stage_${shipment.payment_stage}`, ({ delivered: 'سُلِّمت، لم يُحصَّل بعد', collected: 'حُصِّل المبلغ', payout_ready: 'جاهز للدفع', paid: 'دُفع للمتجر' } as Record<string, string>)[shipment.payment_stage] || shipment.payment_stage)}</dd>
                  </div>
                )}
              </dl>
            </section>
          )}

          {/* Delivery outcome (COD): recorded after the parcel's fate is known. Feeds calibration. */}
          <section className="p-4 rounded-xl bg-[var(--ordium-canvas)]/80 border border-white/5 space-y-2 text-sm" aria-labelledby="delivery-outcome-title">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 id="delivery-outcome-title" className="text-sm font-semibold text-white">{t('dashboard.orders.delivery_outcome', 'نتيجة التسليم')}</h3>
              {/* Current recorded outcome (moved here from the top banner). */}
              <span className={`inline-block whitespace-nowrap text-xs font-semibold px-2 py-0.5 rounded ${outcomeTag.style}`}>{outcomeTag.label}</span>
            </div>
            {carrierReportedFinal ? (
              <>
                <p className="text-[var(--ordium-muted)]">{t('dashboard.orders.shipment.carrier_reported', 'أبلغت شركة التوصيل بالنتيجة. عدّلها يدويًا فقط إذا كانت خاطئة.')}</p>
                <details className="group/manual">
                  <summary className="flex min-h-11 cursor-pointer list-none items-center gap-2 rounded-lg text-[var(--ordium-signal)] hover:underline underline-offset-4 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]">
                    {t('dashboard.orders.shipment.manual_override', 'تعديل يدوي')}
                    <ChevronDown className="w-4 h-4 transition-transform duration-200 motion-reduce:transition-none group-open/manual:rotate-180" aria-hidden="true" />
                  </summary>
                  <div className="flex flex-wrap gap-2 pt-1">{outcomeButtons}</div>
                </details>
              </>
            ) : (<>
            <p className="text-[var(--ordium-muted)]">{t('dashboard.orders.delivery_outcome_hint', 'سجّلها بعد وصول الطرد أو رجوعه. تُستعمل لقياس دقة القرارات على متجرك.')}</p>
            <div className="flex flex-wrap gap-2 pt-1">{outcomeButtons}</div>
            </>)}
            {outcomeSaved && <p className="text-[var(--ordium-success)]" role="status">{t('dashboard.outcome.saved', 'سُجّلت النتيجة:')} {outcomeSaved}. {t('dashboard.outcome.change_hint', 'يمكنك تغييرها بالضغط على نتيجة أخرى.')}</p>}
            {outcomeError && <p className="text-[var(--ordium-danger)]" role="alert">{outcomeError}</p>}
          </section>

          {/* Technical detail for owners and developers: kept out of the agent's way. */}
          <details className="group rounded-xl border border-white/5 bg-[var(--ordium-canvas)]/60 text-sm">
            <summary className="flex min-h-11 cursor-pointer list-none items-center justify-between gap-2 px-4 text-[var(--ordium-muted)] hover:text-white">
              <span className="inline-flex items-center gap-2"><Globe className="w-4 h-4" aria-hidden="true" />{t('dashboard.orders.technical_details', 'تفاصيل تقنية')}</span>
              <ChevronDown className="w-4 h-4 transition-transform group-open:rotate-180" aria-hidden="true" />
            </summary>
            <dl className="grid grid-cols-2 gap-3 px-4 pb-4">
              <div><dt className="text-xs text-[var(--ordium-muted)]">{t('dashboard.orders.ip_address', 'عنوان IP')}</dt><dd className="text-white font-mono" dir="ltr">{order.customer.ip_address || '—'}</dd></div>
              <div><dt className="text-xs text-[var(--ordium-muted)]">{t('dashboard.orders.rules_version', 'إصدار القواعد')}</dt><dd className="text-white font-mono" dir="ltr">{order.risk?.rules_version || '—'}</dd></div>
              <div><dt className="text-xs text-[var(--ordium-muted)]">{t('dashboard.orders.evaluated_in', 'مدة الفحص')}</dt><dd className="text-white font-mono" dir="ltr">{order.risk?.execution_time_ms != null ? `${order.risk.execution_time_ms} ms` : '—'}</dd></div>
              <div><dt className="text-xs text-[var(--ordium-muted)]">{t('dashboard.orders.confidence', 'ثقة مطابقة الهوية')}</dt><dd className="text-white font-mono" dir="ltr">{order.risk?.confidence != null ? `${Math.round(order.risk.confidence * 100)}%` : '—'}</dd></div>
            </dl>
          </details>

          {/* Sticky action bar: the contact outcome is always one tap away while scrolling the overview. */}
          {canConfirm && <div className="sticky bottom-0 z-10 -mx-4 -mb-4 sm:-mx-5 sm:-mb-5 space-y-2 border-t border-white/10 bg-[var(--ordium-surface)] px-4 sm:px-5 pt-3 pb-[max(0.75rem,env(safe-area-inset-bottom))]" role="group" aria-label={t('dashboard.orders.contact_actions', 'نتيجة التواصل')}>
            {editDirty && (
              <p role="status" className={`m-0 text-sm ${leaveWarn ? 'text-[var(--ordium-warning)]' : 'text-[var(--ordium-muted)]'}`}>
                {t('dashboard.confirmation.edit.save_first', 'احفظ تعديل الطلبية أو تجاهله قبل تسجيل النتيجة.')}
                {leaveWarn && <> {t('dashboard.confirmation.edit.leave_again', 'اضغط مرة أخرى خلال 3 ثوانٍ للمغادرة دون حفظ التعديل.')}</>}
              </p>
            )}
            {confirmCancel && (
              <div role="alertdialog" aria-labelledby="cancel-order-q" className="rounded-lg border border-[var(--ordium-danger)]/30 bg-[var(--ordium-danger)]/[0.06] p-3 space-y-2">
                <p id="cancel-order-q" className="text-sm text-[var(--ordium-text)]">{t('dashboard.confirmation.cancel_question', 'إلغاء الطلبية يعني عدم شحنها، ولا يمكن إعادتها إلى «تم التأكيد» بعد ذلك. هل تلغيها؟')}</p>
                <div className="flex flex-wrap gap-2">
                  <Button autoFocus variant="danger" size="sm" isLoading={confirmationLoading} onClick={() => void recordConfirmation('cancelled')}>{t('dashboard.confirmation.cancel_yes', 'نعم، ألغِ الطلبية')}</Button>
                  <Button variant="ghost" size="sm" onClick={() => setConfirmCancel(false)}>{t('dashboard.confirmation.cancel_keep', 'تراجع')}</Button>
                </div>
              </div>
            )}
            <div className="flex items-center gap-2">
              <Button variant="primary" size="md" disabled={confirmationLoading || editDirty} onClick={() => void recordConfirmation('confirmed')} leftIcon={<CheckCircle2 className="w-4 h-4" aria-hidden="true" />} className="flex-1 sm:flex-none">{t('dashboard.confirmation.confirmed', 'تم التأكيد')}</Button>
              {showNextAfterSave && <Button variant="outline" size="md" onClick={goNext} rightIcon={<ChevronLeft className="w-4 h-4 ltr:-scale-x-100" aria-hidden="true" />} className="sm:ms-auto">{t('dashboard.orders.go_next', 'الطلبية التالية')}</Button>}
            </div>
            <div className="flex items-center gap-2">
              <Button variant="outline" size="sm" disabled={confirmationLoading || editDirty} onClick={() => void recordConfirmation('no_answer')} className="flex-1 sm:flex-none">{t('dashboard.confirmation.no_answer', 'لم يرد')}</Button>
              <Button variant="outline" size="sm" disabled={confirmationLoading || editDirty} onClick={() => void recordConfirmation('callback_requested')} className="flex-1 sm:flex-none">{t('dashboard.confirmation.callback', 'معاودة الاتصال')}</Button>
              <Button variant="ghost" size="sm" disabled={confirmationLoading || editDirty} onClick={() => setConfirmCancel(true)} className="ms-auto text-[var(--ordium-danger)]">{t('dashboard.confirmation.cancelled', 'إلغاء الطلب')}</Button>
            </div>
          </div>}
        </div>
      )}

      {/* Tab: Signals */}
      {activeTab === 'signals' && (
        <div role="tabpanel" id="order-panel-signals" aria-labelledby="order-tab-signals" className="space-y-3 text-start">
          {(!order.risk?.signals || order.risk.signals.length === 0) ? (
            <div className="flex items-center justify-center gap-2 py-8 text-sm text-[var(--ordium-muted)]">
              <CheckCircle2 className="w-4 h-4 text-[var(--ordium-success)]" aria-hidden="true" />{t('dashboard.orders.no_signals', 'لم تظهر أي إشارة خطر لهذه الطلبية.')}
            </div>
          ) : (
            order.risk.signals.map((sig, idx) => (
              <div key={sig.id || idx} className="p-3 rounded-xl bg-[var(--ordium-canvas)] border border-white/5 flex items-start justify-between gap-3 text-sm">
                <div className="space-y-1 min-w-0">
                  <div className="flex items-center gap-2">
                    <span aria-hidden="true" className="w-2 h-2 shrink-0 rounded-full" style={{ background: severityTone(sig.severity) }} />
                    <span className="font-semibold text-white">{riskSignalLabel(sig.code, language)}</span>
                  </div>
                  {sig.description && <p className="text-[var(--ordium-muted)] text-xs leading-relaxed">{sig.description}</p>}
                </div>
                <div className="text-end shrink-0">
                  <span className="font-bold text-white tabular-nums" dir="ltr">{sig.weight < 0 ? `−${Math.abs(sig.weight)}` : `+${sig.weight}`}</span>
                  <span className="ms-1 text-xs text-[var(--ordium-muted)]">{t('dashboard.orders.points', 'نقطة')}</span>
                  <span className="block text-xs font-semibold" style={{ color: severityTone(sig.severity) }}>{severityLabel(sig.severity)}</span>
                </div>
              </div>
            ))
          )}
        </div>
      )}

      {/* Tab: Timeline */}
      {activeTab === 'timeline' && (
        <div role="tabpanel" id="order-panel-timeline" aria-labelledby="order-tab-timeline" className="space-y-3 text-start">
          {order.risk?.events?.map((ev, idx) => (
            <div key={ev.id || idx} className="flex items-start gap-3 text-sm">
              <div className="w-2 h-2 rounded-full bg-[var(--ordium-signal)] mt-1.5 shrink-0" aria-hidden="true" />
              <div className="flex-1 pb-3 border-b border-white/5">
                <div className="flex items-center justify-between gap-3">
                  <span className="font-semibold text-white">{riskSignalLabel(ev.type, language)}</span>
                  <span className="text-[var(--ordium-muted)] text-xs tabular-nums" dir="ltr">
                    {new Date(ev.timestamp).toLocaleTimeString(language === 'ar' ? 'ar-DZ' : language === 'fr' ? 'fr-DZ' : 'en-GB')}
                  </span>
                </div>
                {ev.message && <p className="text-[var(--ordium-muted)] mt-0.5 text-xs">{ev.message}</p>}
              </div>
            </div>
          ))}
        </div>
      )}
    </Drawer>
  );
};
