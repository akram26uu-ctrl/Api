import { defineConfig } from 'vitest/config';

// Separate from vite.config.ts on purpose: tests need none of the app plugins.
// Node environment, no DOM. Test files are only ever reached from here, never
// from the app's import graph, so they cannot end up in dist or the prerender.
export default defineConfig({
  test: {
    environment: 'node',
    include: ['src/**/*.test.ts'],
  },
});
