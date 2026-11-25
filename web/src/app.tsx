/**
 * Top level: asks the server whether this install needs setting up and who is
 * logged in, then shows the setup screen, the login screen, or the app.
 */

import { useCallback, useEffect, useState } from 'preact/hooks';
import { api, onSessionEnded, setCsrfToken, type AuthStatus, type Session } from './api';
import { Login } from './pages/Login';
import { Accept, Forgot, Register, Reset, Verify } from './pages/Welcome';
import { Setup } from './pages/Setup';
import { Shell } from './pages/Shell';
import { navigate, usePath } from './router';
import { SessionContext } from './session';
import { describe, Notice } from './ui';

type State =
  | { kind: 'loading' }
  | { kind: 'error'; message: string }
  | { kind: 'setup' }
  | { kind: 'login'; status: AuthStatus }
  | { kind: 'app'; session: Session };

const NO_STATUS: AuthStatus = { setup_required: false, user: null, signup: 'closed', email: false };

export function App() {
  const [state, setState] = useState<State>({ kind: 'loading' });

  const signedIn = useCallback((session: Session) => {
    setCsrfToken(session.csrf_token);
    setState({ kind: 'app', session });
  }, []);

  const signedOut = useCallback(() => {
    setCsrfToken(null);
    setState((current) => ({ kind: 'login', status: current.kind === 'login' ? current.status : NO_STATUS }));
    api<AuthStatus>('/auth/status').then((status) => setState({ kind: 'login', status })).catch(() => undefined);
  }, []);
  const path = usePath();

  useEffect(() => {
    onSessionEnded(signedOut);
    api<AuthStatus>('/auth/status')
      .then((status) => {
        if (status.setup_required) setState({ kind: 'setup' });
        else if (status.user) signedIn(status.user);
        else setState({ kind: 'login', status });
      })
      .catch((error: unknown) => setState({ kind: 'error', message: describe(error) }));
  }, [signedIn, signedOut]);

  switch (state.kind) {
    case 'loading':
      return null;
    case 'error':
      return (
        <main class="auth">
          <Notice tone="error">{state.message}</Notice>
        </main>
      );
    case 'setup':
      // Straight into the getting-started guide.
      return <Setup onDone={(session) => { navigate('/setup', { replace: true }); signedIn(session); }} />;
    case 'login':
      // Pages reached from the login screen or from links in emails.
      if (path === '/register') return <Register status={state.status} />;
      if (path === '/verify') return <Verify onDone={signedIn} />;
      if (path === '/forgot') return <Forgot />;
      if (path === '/reset') return <Reset />;
      if (path === '/invite') return <Accept onDone={signedIn} />;
      return <Login onDone={signedIn} status={state.status} />;
    case 'app': {
      const signOut = async () => {
        await api('/auth/logout', 'POST').catch(() => undefined);
        signedOut();
      };
      return (
        <SessionContext.Provider value={{ session: state.session, signOut, updateUser: signedIn }}>
          <Shell />
        </SessionContext.Provider>
      );
    }
  }
}
