import { Button, Loader, Stack, Text } from '@mantine/core';
import { UserRound } from 'lucide-react';
import React, { useEffect, useMemo, useState } from 'react';
import { createTemporaryUser, getAnonymousSession, persistSession, appUrl, appPathname } from 'depictio-react-core';

import AuthBackground from './components/AuthBackground';
import AuthCard from './components/AuthCard';
import LegacyOAuthCallbackForwarder from './components/LegacyOAuthCallbackForwarder';
import MagicLinkCallback from './components/MagicLinkCallback';
import LoginForm from './components/LoginForm';
import PublicAccessGate from './components/PublicAccessGate';
import InternalReadonlyOption from './components/InternalReadonlyOption';
import RegisterForm from './components/RegisterForm';
import { useAuthMode } from './hooks/useAuthMode';
import { withAuthPreview } from './preview';
import { readSsoErrorCode, ssoErrorMessage } from './ssoErrors';
import './styles/auth.css';

import { SIGN_IN_PATH } from './guestSignIn';
import { postAuthDestination } from './postAuthTarget';
import { useGlassPages } from '../chrome/variants/glass/pages';
import {
  AuthThemeKey,
  GlassAuthBackground,
  GlassAuthCard,
  GlassAuthWait,
} from '../chrome/variants/glass/pages/GlassAuth';
import { useBranding } from '../branding';


type View = 'login' | 'register' | 'oauth-callback' | 'magic-callback';

function detectView(pathname: string): View {
  if (pathname.startsWith('/auth/google/callback')) return 'oauth-callback';
  if (pathname.startsWith('/auth/magic')) return 'magic-callback';
  if (pathname.startsWith('/auth/register')) return 'register';
  return 'login';
}

export default function AuthApp() {
  const initialView = useMemo<View>(() => detectView(appPathname()), []);
  const [view, setView] = useState<View>(initialView);
  const { loading, status: served, error } = useAuthMode();
  const status = useMemo(() => withAuthPreview(served), [served]);
  const [autoSessionError, setAutoSessionError] = useState<string | null>(null);
  const glass = useGlassPages();
  // A failed single sign-on comes back as `/auth?error=<code>`.
  const ssoError = useMemo(() => ssoErrorMessage(readSsoErrorCode()), []);
  const branding = useBranding();
  // `/auth/login` is an explicit request to sign in. On a public instance
  // `/auth` mints a guest session and moves on; here the form is shown
  // instead, so a guest can swap that session for an account.
  const wantsSignIn = useMemo(
    () => appPathname().replace(/\/+$/, '') === SIGN_IN_PATH,
    [],
  );

  // Auto-redirect on /auth load. Three cases:
  // 1. Single-user mode — always fetch a fresh admin session and persist it
  //    before navigating. /auth/me/optional resolves the admin via fallback
  //    so `status.user` is truthy here, but we MUST persist the token first
  //    so /dashboards' API calls carry `Authorization: Bearer <admin>`.
  //    Without this, save_dashboard's get_user_or_anonymous falls back to
  //    the anonymous user and dashboards land in "Accessed" with the wrong
  //    owner.
  // 2. Public/demo mode — mint a fresh temporary user (no anonymous
  //    intermediate) and persist before navigating. Mirrors single-user
  //    behavior so visitors land directly in /dashboards. Unless the
  //    deployment sets a shared access code, in which case nothing is minted
  //    here and PublicAccessGate asks for it first.
  // 3. Standard mode with an already-resolved session — bounce straight
  //    through without touching localStorage.
  useEffect(() => {
    if (view === 'oauth-callback' || view === 'magic-callback') return;
    if (loading || !status) return;

    let cancelled = false;
    (async () => {
      try {
        if (status.is_single_user_mode) {
          const session = await getAnonymousSession();
          if (cancelled) return;
          persistSession(session);
        } else if (status.is_public_mode) {
          if (wantsSignIn) return; // show the sign-in form, keep the guest session
          // A protected public deployment asks for its shared code first, so
          // the session is minted by the gate rather than on page load.
          if (status.public_access_code_required) return;
          const session = await createTemporaryUser();
          if (cancelled) return;
          persistSession(session);
        } else if (!status.user) {
          return; // let the login form render
        }
        window.location.assign(appUrl(postAuthDestination()));
      } catch (err) {
        console.error(err);
        if (!cancelled) {
          setAutoSessionError(
            'Failed to start session. Check the backend configuration.',
          );
        }
      }
    })();

    return () => { cancelled = true; };
  }, [loading, status, view, wantsSignIn]);

  const providers = status?.sso_providers ?? [];
  // Read-only access without an account: the server offers it to this request,
  // from an internal network (#1526) or, where the instance opens "Public"
  // projects to everyone, from anywhere. Never beside a session.
  const internalOffer = Boolean(
    status?.internal_readonly?.available &&
      !status.user &&
      !status.is_public_mode &&
      !status.is_single_user_mode,
  );

  const offerScope = status?.internal_readonly?.scope === 'public' ? 'public' : 'internal';

  const handleSuccess = () => window.location.assign(appUrl(postAuthDestination()));

  if (glass) {
    const appName = branding?.app_name || 'depictio';
    // The password form goes only when another door is open (an SSO provider).
    const showCredentials =
      !(status?.password_login_disabled ?? false) ||
      !(providers.length > 0);
    let card: React.ReactNode;
    if (view === 'oauth-callback') card = <LegacyOAuthCallbackForwarder />;
    else if (view === 'magic-callback') card = <MagicLinkCallback />;
    else if (loading) {
      card = (
        <GlassAuthCard title={`Opening ${appName}`}>
          <GlassAuthWait text="Checking how this instance signs people in." />
        </GlassAuthCard>
      );
    } else if (error) {
      card = (
        <GlassAuthCard title={`${appName} could not start`} lede="The server did not answer the sign-in check.">
          <p className="gp-auth-error" role="alert">{error}</p>
        </GlassAuthCard>
      );
    } else if (status?.is_public_mode && status?.public_access_code_required && !wantsSignIn) {
      card = (
        <GlassAuthCard
          title="Enter the access code"
          lede="This instance is open to anyone with its access code. You continue as a guest, no account needed."
        >
          <PublicAccessGate onSuccess={handleSuccess} />
        </GlassAuthCard>
      );
    } else if ((status?.is_single_user_mode || (status?.is_public_mode && !wantsSignIn))) {
      card = (
        <GlassAuthCard title={status.is_single_user_mode ? 'Starting your session' : 'Starting a guest session'}>
          {autoSessionError ? (
            <p className="gp-auth-error" role="alert">{autoSessionError}</p>
          ) : (
            <GlassAuthWait
              text={status.is_single_user_mode ? 'Signing you in to this single-user instance.' : 'Creating a temporary guest account.'}
            />
          )}
        </GlassAuthCard>
      );
    } else if (view === 'register' && !status?.registration_disabled) {
      card = (
        <GlassAuthCard
          title="Create your account"
          lede="Keep your dashboards and projects in one place."
          foot={
            <>
              <span>Already have an account?</span>
              <button type="button" className="gp-auth-link" onClick={() => setView('login')} data-testid="open-login-form">
                Sign in
              </button>
            </>
          }
        >
          <RegisterForm onSwitchToLogin={() => setView('login')} onSuccess={handleSuccess} />
        </GlassAuthCard>
      );
    } else {
      card = (
        <GlassAuthCard
          title="Sign in"
          lede="Open your dashboards and their projects."
          foot={
            !status?.registration_disabled && showCredentials ? (
              <>
                <span>New here?</span>
                <button type="button" className="gp-auth-link" onClick={() => setView('register')} data-testid="open-register-form">
                  Create an account
                </button>
              </>
            ) : undefined
          }
        >
          <LoginForm
            providers={providers}
            ssoError={ssoError}
            passwordLoginDisabled={status?.password_login_disabled ?? false}
            onSuccess={handleSuccess}
          />
          {wantsSignIn && status?.is_public_mode && (
            // Signing in was the visitor's own request; this is the way back to
            // the read-only session they already have.
            <>
              <div className="gp-auth-or">or</div>
              <Button
                variant="default"
                fullWidth
                leftSection={<UserRound size={18} strokeWidth={1.8} aria-hidden />}
                onClick={handleSuccess}
                data-testid="continue-as-guest"
              >
                Continue as guest
              </Button>
            </>
          )}
          {internalOffer && <InternalReadonlyOption glass scope={offerScope} />}
        </GlassAuthCard>
      );
    }
    return (
      <>
        <GlassAuthBackground />
        <AuthThemeKey />
        <div className="auth-page-content">{card}</div>
      </>
    );
  }

  return (
    <>
      <AuthBackground />
      <div className="auth-page-content">
        {view === 'oauth-callback' ? (
          <LegacyOAuthCallbackForwarder />
        ) : view === 'magic-callback' ? (
          <MagicLinkCallback />
        ) : loading ? (
          <AuthCard heading="Welcome to Depictio :">
            <Stack align="center" gap="md">
              <Loader />
              <Text c="dimmed">Loading…</Text>
            </Stack>
          </AuthCard>
        ) : error ? (
          <AuthCard heading="Welcome to Depictio :">
            <Text c="red" ta="center">{error}</Text>
          </AuthCard>
        ) : status?.is_public_mode && status?.public_access_code_required && !wantsSignIn ? (
          <AuthCard heading="Welcome to Depictio :">
            <PublicAccessGate onSuccess={handleSuccess} />
          </AuthCard>
        ) : (status?.is_single_user_mode || (status?.is_public_mode && !wantsSignIn)) ? (
          <AuthCard heading="Welcome to Depictio :">
            <Stack align="center" gap="md">
              {autoSessionError ? (
                <Text c="red" ta="center">{autoSessionError}</Text>
              ) : (
                <>
                  <Loader />
                  <Text c="dimmed">
                    {status.is_single_user_mode
                      ? 'Starting single-user session…'
                      : 'Starting temporary session…'}
                  </Text>
                </>
              )}
            </Stack>
          </AuthCard>
        ) : view === 'register' && !status?.registration_disabled ? (
          <AuthCard heading="Please register :">
            <RegisterForm
              onSwitchToLogin={() => setView('login')}
              onSuccess={handleSuccess}
            />
          </AuthCard>
        ) : (
          <AuthCard heading="Welcome to Depictio :">
            <LoginForm
              providers={providers}
              ssoError={ssoError}
              passwordLoginDisabled={status?.password_login_disabled ?? false}
              onSwitchToRegister={
                status?.registration_disabled ? undefined : () => setView('register')
              }
              onSuccess={handleSuccess}
            />
            {internalOffer && <InternalReadonlyOption scope={offerScope} />}
          </AuthCard>
        )}
      </div>
    </>
  );
}
