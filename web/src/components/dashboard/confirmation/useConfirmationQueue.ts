/** Loads one queue tab, the tab counts and the nearest scheduled call; refreshes every 30 s while the page is visible, and on focus. */
import { useCallback, useEffect, useRef, useState } from 'react';
import { ordiumClient } from '../../../lib/api/client';
import type { ConfirmationQueueItem, ConfirmationQueuePage, ConfirmationQueueScope } from '../../../lib/api/types';

export const QUEUE_POLL_MS = 30_000;
const DEFAULT_MAX_ATTEMPTS = 4;
const EMPTY_COUNTS: ConfirmationQueuePage['counts'] = { due: 0, scheduled: 0, unreachable: 0, mine: 0 };

export interface ConfirmationQueueState {
  items: ConfirmationQueueItem[];
  counts: ConfirmationQueuePage['counts'];
  /** `callback_at` of the earliest call scheduled later (not yet due), if any. */
  nextScheduledAt: string | null;
  maxAttempts: number;
  loading: boolean;
  error: unknown;
  refresh: () => Promise<void>;
}

interface QueueOptions {
  /** While true (the call screen is open) nothing polls; it refreshes once when it turns false. */
  paused?: boolean;
  /** The merchant's attempt limit, loaded once by the page (settings are not fetched here). */
  maxAttempts?: number | null;
}

export function useConfirmationQueue(scope: ConfirmationQueueScope, { paused = false, maxAttempts = null }: QueueOptions = {}): ConfirmationQueueState {
  const [page, setPage] = useState<ConfirmationQueuePage | null>(null);
  const [nextScheduledAt, setNextScheduledAt] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const latest = useRef(0);
  const startedAt = useRef(0);

  const refresh = useCallback(async () => {
    const request = ++latest.current;
    startedAt.current = Date.now();
    try {
      const result = await ordiumClient.getConfirmationQueue(scope);
      let next: string | null = null;
      if (scope === 'scheduled') next = result.data[0]?.callback_at ?? null;
      else if (result.counts.scheduled > 0) next = (await ordiumClient.getConfirmationQueue('scheduled', 1)).data[0]?.callback_at ?? null;
      if (request !== latest.current) return;
      setPage(result);
      setNextScheduledAt(next);
      setError(null);
    } catch (err) {
      if (request === latest.current) setError(err);
    } finally {
      if (request === latest.current) setLoading(false);
    }
  }, [scope]);

  // A new tab shows its own rows: drop the previous tab's rows (counts stay) and load.
  useEffect(() => {
    setLoading(true);
    setPage(prev => (prev ? { data: [], counts: prev.counts } : prev));
    void refresh();
  }, [refresh]);

  // Back from the call screen: one refresh, then polling resumes.
  const wasPaused = useRef(paused);
  useEffect(() => {
    if (wasPaused.current && !paused) void refresh();
    wasPaused.current = paused;
  }, [paused, refresh]);

  // Poll while the page is visible; reload as soon as it becomes visible again.
  useEffect(() => {
    if (paused) return;
    let timer: number | undefined;
    const start = () => { if (timer === undefined) timer = window.setInterval(() => { void refresh(); }, QUEUE_POLL_MS); };
    const stop = () => { if (timer !== undefined) { window.clearInterval(timer); timer = undefined; } };
    const onVisibility = () => {
      if (document.visibilityState === 'visible') { void refresh(); start(); } else stop();
    };
    // A change event right after a refresh (e.g. the release that follows the call screen) adds nothing.
    const onUpdated = () => { if (Date.now() - startedAt.current > 2000) void refresh(); };
    // Back from the phone app or another window: the queue may have moved meanwhile.
    const onFocus = () => { if (document.visibilityState === 'visible') void refresh(); };
    if (document.visibilityState === 'visible') start();
    document.addEventListener('visibilitychange', onVisibility);
    window.addEventListener('focus', onFocus);
    window.addEventListener('ordium:confirmation-updated', onUpdated);
    return () => {
      stop();
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('focus', onFocus);
      window.removeEventListener('ordium:confirmation-updated', onUpdated);
    };
  }, [paused, refresh]);

  return {
    items: page?.data ?? [],
    counts: page?.counts ?? EMPTY_COUNTS,
    nextScheduledAt,
    maxAttempts: maxAttempts ?? DEFAULT_MAX_ATTEMPTS,
    loading,
    error,
    refresh,
  };
}
