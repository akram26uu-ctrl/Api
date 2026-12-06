import { describe, expect, it } from 'vitest';
import { broadcastSignedIn, onSignedInElsewhere } from './sessionEvents';

describe('cross-tab sign-in signal', () => {
  it('delivers the signed-in user id to listeners in other contexts', async () => {
    const seen: string[] = [];
    const stop = onSignedInElsewhere(id => seen.push(id));
    broadcastSignedIn('user-b');
    await new Promise(resolve => setTimeout(resolve, 50));
    stop();
    expect(seen).toEqual(['user-b']);
  });

  it('ignores the sign-out message', async () => {
    const seen: string[] = [];
    const stop = onSignedInElsewhere(id => seen.push(id));
    const ch = new BroadcastChannel('ordium-auth');
    ch.postMessage('signed_out');
    ch.close();
    await new Promise(resolve => setTimeout(resolve, 50));
    stop();
    expect(seen).toEqual([]);
  });
});
