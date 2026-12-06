/**
 * Browser-wide session signals: an expired session (any 401 from the dashboard/account APIs)
 * and sign-out in another tab both send the user back to the sign-in page with a clear notice.
 */
export type SessionEndReason = 'expired' | 'signed_out';

const EVENT_NAME = 'ordium:session-ended';
const CHANNEL_NAME = 'ordium-auth';
let lastNotified = 0;

function channel(): BroadcastChannel | null {
  try {
    return typeof BroadcastChannel !== 'undefined' ? new BroadcastChannel(CHANNEL_NAME) : null;
  } catch {
    return null;
  }
}

/** Called by API clients when the server rejects the session cookie. */
export function notifySessionExpired(): void {
  const now = Date.now();
  if (now - lastNotified < 2000) return; // many parallel requests fail at once
  lastNotified = now;
  window.dispatchEvent(new CustomEvent<SessionEndReason>(EVENT_NAME, { detail: 'expired' }));
}

/** Called after a deliberate sign-out so other open tabs leave the dashboard too. */
export function broadcastSignOut(): void {
  const ch = channel();
  ch?.postMessage('signed_out');
  ch?.close();
}

const SIGNED_IN_PREFIX = 'signed_in:';

/**
 * A tab now shows this signed-in user. Every open tab shares one session cookie, so a sign-in
 * as someone else in another tab silently changes who the other tabs act as; they listen for
 * this and reload their session instead of showing the previous account.
 */
export function broadcastSignedIn(userId: string): void {
  const ch = channel();
  ch?.postMessage(`${SIGNED_IN_PREFIX}${userId}`);
  ch?.close();
}

export function onSignedInElsewhere(handler: (userId: string) => void): () => void {
  const ch = channel();
  if (ch) ch.onmessage = message => {
    if (typeof message.data === 'string' && message.data.startsWith(SIGNED_IN_PREFIX)) handler(message.data.slice(SIGNED_IN_PREFIX.length));
  };
  return () => { ch?.close(); };
}

export function onSessionEnded(handler: (reason: SessionEndReason) => void): () => void {
  const local = (event: Event) => handler((event as CustomEvent<SessionEndReason>).detail);
  window.addEventListener(EVENT_NAME, local);
  const ch = channel();
  if (ch) ch.onmessage = message => { if (message.data === 'signed_out') handler('signed_out'); };
  return () => {
    window.removeEventListener(EVENT_NAME, local);
    ch?.close();
  };
}

const PERMISSIONS_EVENT = 'ordium:permissions-stale';

/** A request was refused for lack of permission: the member's permissions may have changed. */
export function notifyPermissionsStale(): void {
  window.dispatchEvent(new Event(PERMISSIONS_EVENT));
}

export function onPermissionsStale(handler: () => void): () => void {
  window.addEventListener(PERMISSIONS_EVENT, handler);
  return () => window.removeEventListener(PERMISSIONS_EVENT, handler);
}
