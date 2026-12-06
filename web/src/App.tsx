/** ORDIUM Web Platform Entry Point */
import React, { lazy, Suspense, useState, useEffect, useRef } from 'react';
import { Analytics } from '@vercel/analytics/react';
import { authApi } from './lib/api/auth';
import { broadcastSignedIn, broadcastSignOut, onSessionEnded, onSignedInElsewhere } from './lib/api/sessionEvents';
import { AuthSession } from './lib/api/types';
import { DataStreamCanvas } from './components/3d/DataStreamCanvas';
import { Navbar } from './components/common/Navbar';
import { Footer } from './components/common/Footer';
import { HeroSection } from './components/marketing/HeroSection';
import { IdentitySection } from './components/marketing/IdentitySection';
import { PipelineSection } from './components/marketing/PipelineSection';
import { ExplainableCard } from './components/marketing/ExplainableCard';
import { FraudClusterSection } from './components/marketing/FraudClusterSection';
import { ManualConfirmationSection } from './components/marketing/ManualConfirmationSection';
import { DeveloperSection } from './components/marketing/DeveloperSection';
import { RoadmapSection } from './components/marketing/RoadmapSection';
import { LanguageProvider, useLanguage } from './i18n/LanguageContext';
import { ErrorBoundary } from './components/common/ErrorBoundary';

declare const __ORDIUM_VERCEL_ANALYTICS__: boolean;
const VERCEL_ANALYTICS_ENABLED = typeof __ORDIUM_VERCEL_ANALYTICS__ !== 'undefined' && __ORDIUM_VERCEL_ANALYTICS__;

const PUBLIC_ROUTES = ['/', '/platform', '/intelligence', '/security', '/developers', '/pricing', '/docs', '/company', '/terms', '/privacy'];

const PricingPage = lazy(() => import('./components/pages/PricingPage').then(m => ({ default: m.PricingPage })));
const DocsPage = lazy(() => import('./components/pages/DocsPage').then(m => ({ default: m.DocsPage })));
const SecurityPage = lazy(() => import('./components/pages/SecurityPage').then(m => ({ default: m.SecurityPage })));
const PlatformPage = lazy(() => import('./components/pages/PlatformPage').then(m => ({ default: m.PlatformPage })));
const CompanyPage = lazy(() => import('./components/pages/CompanyPage').then(m => ({ default: m.CompanyPage })));
const LegalPage = lazy(() => import('./components/pages/LegalPage').then(m => ({ default: m.LegalPage })));
const LoginPage = lazy(() => import('./components/pages/LoginPage').then(m => ({ default: m.LoginPage })));
const RegisterPage = lazy(() => import('./components/pages/RegisterPage').then(m => ({ default: m.RegisterPage })));
const AcceptInvitePage = lazy(() => import('./components/pages/AcceptInvitePage').then(m => ({ default: m.AcceptInvitePage })));
const GoogleCallbackPage = lazy(() => import('./components/pages/GoogleCallbackPage').then(m => ({ default: m.GoogleCallbackPage })));
const ForgotPasswordPage = lazy(() => import('./components/pages/ForgotPasswordPage').then(m => ({ default: m.ForgotPasswordPage })));
const ResetPasswordPage = lazy(() => import('./components/pages/ResetPasswordPage').then(m => ({ default: m.ResetPasswordPage })));
const VerifyEmailPage = lazy(() => import('./components/pages/VerifyEmailPage').then(m => ({ default: m.VerifyEmailPage })));
const ErrorPage = lazy(() => import('./components/pages/ErrorPage').then(m => ({ default: m.ErrorPage })));
const DashboardLayout = lazy(() => import('./components/dashboard/DashboardLayout').then(m => ({ default: m.DashboardLayout })));

/** `initialPath` lets the build-time prerender render a route without a browser. */
export function AppContent({ initialPath }: { initialPath?: string } = {}) {
  const { t } = useLanguage();
  const [viewMode, setViewMode] = useState<'website' | 'dashboard'>(() => typeof window !== 'undefined' && window.location.pathname === '/dashboard' ? 'dashboard' : 'website');
  const [authSession, setAuthSession] = useState<AuthSession | null>(null);
  const [authChecking, setAuthChecking] = useState(false);
  const [currentPath, setCurrentPath] = useState<string>(() => initialPath ?? (typeof window !== 'undefined' && window.location.pathname ? window.location.pathname : '/'));

  useEffect(() => {
    if (viewMode !== 'dashboard') return;
    if (authSession) { setAuthChecking(false); return; }
    let active = true;
    setAuthChecking(true);
    authApi.me().then(session => { if (active) setAuthSession(session); }).catch(() => {
      if (active) { setAuthSession(null); setViewMode('website'); setCurrentPath('/login'); window.history.pushState(null, '', '/login'); }
    }).finally(() => { if (active) setAuthChecking(false); });
    return () => { active = false; };
  }, [viewMode, authSession]);

  // Session expired mid-use (any 401) or signed out in another tab: return to sign-in with a notice
  // instead of leaving the dashboard showing errors.
  // Only a tab that is showing the dashboard is sent to sign-in. A tab on the public site (including
  // the tab that just signed out, which also hears its own broadcast) stays where it is.
  const viewModeRef = useRef(viewMode);
  viewModeRef.current = viewMode;
  useEffect(() => onSessionEnded(reason => {
    if (viewModeRef.current !== 'dashboard') return;
    setAuthSession(null);
    setViewMode('website');
    setCurrentPath('/login');
    try { window.history.pushState(null, '', `/login?session=${reason}`); } catch { /* Restricted environments. */ }
  }), []);

  // Tell the other tabs who this tab is signed in as; a tab showing a different account reloads
  // its session (its requests already carry the new cookie) instead of mixing two accounts.
  const authUserRef = useRef<string | null>(null);
  authUserRef.current = authSession?.user.id ?? null;
  useEffect(() => { if (authSession) broadcastSignedIn(String(authSession.user.id)); }, [authSession]);
  useEffect(() => onSignedInElsewhere(userId => {
    if (viewModeRef.current === 'dashboard' && authUserRef.current && authUserRef.current !== userId) setAuthSession(null);
  }), []);

  useEffect(() => {
    const handlePopState = () => {
      const path = window.location.pathname || '/';
      if (path === '/dashboard') setViewMode('dashboard');
      else { setViewMode('website'); setCurrentPath(path); }
    };
    window.addEventListener('popstate', handlePopState);
    return () => window.removeEventListener('popstate', handlePopState);
  }, []);

  const navigateTo = (path: string) => {
    if (path === '/dashboard') setViewMode('dashboard');
    else {
      setViewMode('website'); setCurrentPath(path);
      try { window.history.pushState(null, '', path); } catch { /* Restricted environments. */ }
    }
    const reduceMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    window.scrollTo({ top: 0, behavior: reduceMotion ? 'auto' : 'smooth' });
  };

  const handleLaunchDashboard = (verifiedSession?: AuthSession) => {
    // Without the new session in hand, drop any session kept from before (e.g. the dashboard
    // was left with the Back button) so the dashboard asks the server who is signed in now.
    setAuthSession(verifiedSession ?? null);
    setViewMode('dashboard');
    try { window.history.pushState(null, '', '/dashboard'); } catch { /* Ignore. */ }
  };
  const handleExitToWebsite = () => {
    setViewMode('website'); setCurrentPath('/');
    try { window.history.pushState(null, '', '/'); } catch { /* Ignore. */ }
  };

  if (viewMode === 'dashboard') {
    if (authChecking) return <FullScreenStatus label={t('ui.authenticating', 'Restoring your ORDIUM session…')} />;
    if (!authSession) return <div className="min-h-screen bg-[#080B12] text-white flex items-center justify-center px-6"><div className="ordium-auth-card w-full max-w-md p-6 text-center"><h1 className="text-lg font-semibold">{t('ui.dashboard_title', 'ORDIUM Dashboard')}</h1><p className="mt-2 text-sm text-[#A1AEC1]">{t('ui.session_lost', 'Your session could not be restored. Please sign in again.')}</p><button type="button" className="mt-5 min-h-11 rounded-lg bg-[#22D3EE] px-4 py-2 text-sm font-semibold text-[#061018] hover:bg-[#67E8F9]" onClick={() => { setViewMode('website'); setCurrentPath('/login'); window.history.replaceState(null, '', '/login'); }}>{t('nav.sign_in', 'Sign in')}</button></div></div>;
    return <DashboardLayout key={`${authSession.user.id}:${authSession.organization?.id ?? ''}`} session={authSession} onLogout={() => { void authApi.logout().finally(broadcastSignOut); setAuthSession(null); handleExitToWebsite(); }} />;
  }

  const errorRoutes: Record<string, number> = { '/403': 403, '/forbidden': 403, '/404': 404, '/not-found': 404, '/429': 429, '/500': 500, '/503': 503, '/service-unavailable': 503 };
  if (errorRoutes[currentPath]) return <ErrorPage statusCode={errorRoutes[currentPath]} onNavigate={navigateTo} />;
  if (currentPath === '/login') return <LoginPage onNavigate={navigateTo} onLaunchConsole={handleLaunchDashboard} onLoginSuccess={handleLaunchDashboard} />;
  if (currentPath === '/forgot-password') return <ForgotPasswordPage onNavigate={navigateTo} />;
  if (currentPath === '/reset-password') {
    const token = new URLSearchParams(window.location.search).get('token') || '';
    return <ResetPasswordPage token={token} onNavigate={navigateTo} />;
  }
  if (currentPath === '/verify-email') {
    const token = new URLSearchParams(window.location.search).get('token') || '';
    return <VerifyEmailPage token={token} onNavigate={navigateTo} onVerified={handleLaunchDashboard} />;
  }
  if (currentPath === '/accept-invite') {
    const token = new URLSearchParams(window.location.search).get('token') || '';
    return <AcceptInvitePage token={token} onNavigate={navigateTo} onJoined={handleLaunchDashboard} />;
  }
  if (currentPath === '/register') return <RegisterPage onNavigate={navigateTo} onLaunchConsole={handleLaunchDashboard} />;
  if (currentPath === '/register/google') return <RegisterPage key="google" googleSignup onNavigate={navigateTo} onLaunchConsole={handleLaunchDashboard} />;
  if (currentPath === '/auth/google/callback') return <GoogleCallbackPage onNavigate={navigateTo} onSignedIn={handleLaunchDashboard} />;

  return <div className="marketing-shell min-h-screen bg-[#080B12] text-[#F8FAFC] flex flex-col relative selection:bg-[#22d3ee]/30 selection:text-white">
    <a href="#main-content" className="ordium-skip-link">{t('ui.skip_to_content', 'Skip to main content')}</a>
    <DataStreamCanvas />
    <Navbar currentPath={currentPath} onNavigate={navigateTo} onOpenDashboard={handleLaunchDashboard} />
    <main id="main-content" tabIndex={-1} className="flex-1 relative z-10 outline-none">
      {currentPath === '/' && <><HeroSection onStart={handleLaunchDashboard} onExploreApi={() => navigateTo('/docs')} /><IdentitySection /><PipelineSection /><ExplainableCard /><FraudClusterSection /><ManualConfirmationSection /><DeveloperSection onViewDocs={() => navigateTo('/docs')} /><RoadmapSection /></>}
      {currentPath === '/platform' && <PlatformPage />}
      {currentPath === '/intelligence' && <div className="py-8"><IdentitySection /><FraudClusterSection /></div>}
      {currentPath === '/security' && <SecurityPage />}
      {currentPath === '/developers' && <div className="py-8"><DeveloperSection onViewDocs={() => navigateTo('/docs')} /><DocsPage /></div>}
      {currentPath === '/pricing' && <PricingPage onSelectPlan={() => handleLaunchDashboard()} onOpenDashboard={handleLaunchDashboard} />}
      {currentPath === '/docs' && <DocsPage />}
      {currentPath === '/company' && <CompanyPage />}
      {currentPath === '/terms' && <LegalPage doc="terms" onNavigate={navigateTo} />}
      {currentPath === '/privacy' && <LegalPage doc="privacy" onNavigate={navigateTo} />}
      {!PUBLIC_ROUTES.includes(currentPath) && <ErrorPage statusCode={404} onNavigate={navigateTo} embedded />}
    </main>
    <Footer onNavigate={navigateTo} />
  </div>;
}

const FullScreenStatus: React.FC<{ label: string }> = ({ label }) => (
  <div className="min-h-screen bg-[#080B12] text-white flex flex-col items-center justify-center gap-4" role="status" aria-live="polite">
    <span aria-hidden="true" className="h-8 w-8 rounded-full border-2 border-white/10 border-t-[#52D9E8] animate-spin" />
    <span className="text-sm text-[#A5B1C3]">{label}</span>
  </div>
);

const AppLoading: React.FC = () => {
  const { t } = useLanguage();
  return <FullScreenStatus label={t('ui.loading_app', 'Loading ORDIUM…')} />;
};

export default function App({ initialPath }: { initialPath?: string } = {}) {
  return <LanguageProvider><ErrorBoundary variant="page"><Suspense fallback={<AppLoading />}><AppContent initialPath={initialPath} /></Suspense></ErrorBoundary>{VERCEL_ANALYTICS_ENABLED && <Analytics />}</LanguageProvider>;
}
