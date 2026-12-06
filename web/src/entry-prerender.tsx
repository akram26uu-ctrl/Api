/** Build-time render of the public pages into static HTML (see prerender.mjs).
 *  Crawlers and AI assistants that do not run JavaScript read this HTML; in the
 *  browser main.tsx hydrates it. prerenderToNodeStream waits for the lazy page
 *  chunks, so pages like /pricing are rendered in full, not as the loading state. */
import React from 'react';
import { prerenderToNodeStream } from 'react-dom/static';
import App from './App';

export async function render(path: string): Promise<string> {
  const { prelude } = await prerenderToNodeStream(<App initialPath={path} />);
  const chunks: Buffer[] = [];
  for await (const chunk of prelude) chunks.push(Buffer.from(chunk));
  return Buffer.concat(chunks).toString('utf8');
}
