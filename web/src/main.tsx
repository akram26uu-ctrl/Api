import {StrictMode} from 'react';
import {createRoot, hydrateRoot} from 'react-dom/client';
import App from './App.tsx';
import './index.css';
import './dashboard-2027.css';

// Set the primary locale before React mounts to avoid an LTR flash on first load.
try {
  document.documentElement.lang = 'ar';
  document.documentElement.dir = 'rtl';
} catch {
  // Ignore non-browser environments.
}

const root = document.getElementById('root')!;
const app = (
  <StrictMode>
    <App />
  </StrictMode>
);
// Public pages arrive pre-rendered (prerender.mjs): hydrate that HTML so it stays on
// screen while lazy page chunks load. Other routes start empty and render normally.
if (root.firstElementChild) hydrateRoot(root, app);
else createRoot(root).render(app);
