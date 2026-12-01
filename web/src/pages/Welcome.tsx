/**
 * The pages people reach before they're logged in, from the login screen or from a link in
 * an email: signing up, confirming a sign-up, a forgotten password, and accepting an invitation.
 */

import { useEffect, useState } from 'preact/hooks';
import { api, type AuthStatus, type Session } from '../api';
import { Brand } from '../nav';
import { Link, navigate } from '../router';
import { Button, describe, Field, Notice, useSubmit } from '../ui';

const token = () => new URLSearchParams(location.search).get('token') ?? '';
const PASSWORD_HINT = 'At least 10 characters. A few random words works well.';

function Card({ title, children }: { title: string; children: preact.ComponentChildren }) {
  return (
    <main class="auth">
      <div class="card auth__card">
        <Brand />
        <h1>{title}</h1>
        {children}
      </div>
    </main>
  );
}

function BackToLogin() {
  return <p class="muted small"><Link href="/">Back to log in</Link></p>;
}

export function Register({ status }: { status: AuthStatus }) {
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [account, setAccount] = useState('');
  const [sent, setSent] = useState<string | null>(null);
  const { busy, error, onSubmit } = useSubmit(async () => {
    const reply = await api<{ email: string }>('/auth/register', 'POST', { name, email, password, account });
    setSent(reply.email);
  });

  if (status.signup !== 'open') {
    return (
      <Card title="Sign-up is by invitation">
        <Notice>This Campaign isn’t taking new sign-ups. Ask whoever runs it for an invitation.</Notice>
        <BackToLogin />
      </Card>
    );
  }
  if (sent) {
    return (
      <Card title="Check your email">
        <Notice tone="success">We’ve sent a link to <strong>{sent}</strong>. Follow it within 24 hours to finish signing up.</Notice>
        <p class="muted small">Nothing there? Look in your spam folder.</p>
        <BackToLogin />
      </Card>
    );
  }
  return (
    <Card title="Create your account">
      <form class="auth__form" onSubmit={onSubmit}>
        <p class="muted">Your own account to write and send email campaigns. You can invite other people later.</p>
        {error && <Notice tone="error">{error}</Notice>}
        <Field label="Your name" value={name} onValue={setName} autoComplete="name" required />
        <Field label="Email" type="email" value={email} onValue={setEmail} autoComplete="email" required />
        <Field label="Password" type="password" value={password} onValue={setPassword} autoComplete="new-password"
               hint={PASSWORD_HINT} required />
        <Field label="Business or organisation" value={account} onValue={setAccount} autoComplete="organization"
               hint="What to call your account. You can change it later." />
        <Button type="submit" variant="primary" busy={busy}>Sign up</Button>
      </form>
      <p class="muted small">Already have a login? <Link href="/">Log in</Link></p>
    </Card>
  );
}

export function Verify({ onDone }: { onDone: (session: Session) => void }) {
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api<Session>('/auth/verify', 'POST', { token: token() })
      .then((session) => { navigate('/setup', { replace: true }); onDone(session); })
      .catch((e: unknown) => setError(describe(e)));
  }, [onDone]);
  return (
    <Card title={error ? 'That link didn’t work' : 'Confirming your email…'}>
      {error && <Notice tone="error">{error}</Notice>}
      {error && <p class="muted small">Sign up again for a new link, or <Link href="/">log in</Link> if you already have.</p>}
    </Card>
  );
}

export function Forgot() {
  const [email, setEmail] = useState('');
  const [sent, setSent] = useState(false);
  const { busy, error, onSubmit } = useSubmit(async () => {
    await api('/auth/forgot', 'POST', { email });
    setSent(true);
  });
  return (
    <Card title="Forgotten your password?">
      {sent ? (
        <Notice tone="success">If {email} has a login here, a link to choose a new password is on its way. It works for an hour.</Notice>
      ) : (
        <form class="auth__form" onSubmit={onSubmit}>
          <p class="muted">We’ll email you a link to choose a new one.</p>
          {error && <Notice tone="error">{error}</Notice>}
          <Field label="Email" type="email" value={email} onValue={setEmail} autoComplete="email" required />
          <Button type="submit" variant="primary" busy={busy}>Send the link</Button>
        </form>
      )}
      <BackToLogin />
    </Card>
  );
}

export function Reset() {
  const [password, setPassword] = useState('');
  const [done, setDone] = useState(false);
  const { busy, error, onSubmit } = useSubmit(async () => {
    await api('/auth/reset', 'POST', { token: token(), password });
    setDone(true);
  });
  return (
    <Card title="Choose a new password">
      {done ? (
        <>
          <Notice tone="success">Password changed. You’ve been logged out everywhere; log in with the new one.</Notice>
          <BackToLogin />
        </>
      ) : (
        <form class="auth__form" onSubmit={onSubmit}>
          {error && <Notice tone="error">{error}</Notice>}
          <Field label="New password" type="password" value={password} onValue={setPassword} autoComplete="new-password"
                 hint={PASSWORD_HINT} required />
          <Button type="submit" variant="primary" busy={busy}>Save</Button>
          <BackToLogin />
        </form>
      )}
    </Card>
  );
}

interface Invitation {
  email: string;
  kind: 'member' | 'account';
  name: string;
  account: string | null;
  role: 'owner' | 'user' | null;
  invited_by: string;
}

export function Accept({ onDone }: { onDone: (session: Session) => void }) {
  const [invite, setInvite] = useState<Invitation | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [password, setPassword] = useState('');
  const [account, setAccount] = useState('');
  useEffect(() => {
    api<Invitation>(`/auth/invitation?token=${encodeURIComponent(token())}`)
      .then((found) => { setInvite(found); setName(found.name); })
      .catch((e: unknown) => setProblem(describe(e)));
  }, []);
  const { busy, error, onSubmit } = useSubmit(async () => {
    const session = await api<Session>('/auth/accept', 'POST', { token: token(), name, password, account });
    navigate(invite?.kind === 'account' ? '/setup' : '/campaigns', { replace: true });
    onDone(session);
  });

  if (problem) {
    return (
      <Card title="That invitation didn’t work">
        <Notice tone="error">{problem}</Notice>
        <BackToLogin />
      </Card>
    );
  }
  if (!invite) return <Card title="Opening your invitation…">{null}</Card>;
  return (
    <Card title={invite.kind === 'member' ? `Join ${invite.account}` : 'Welcome to StudioApps Campaign'}>
      <form class="auth__form" onSubmit={onSubmit}>
        <p class="muted">
          {invite.kind === 'member'
            ? `${invite.invited_by} invited you to work on ${invite.account}’s emails as ${invite.role === 'owner' ? 'an owner' : 'a user'}.`
            : `${invite.invited_by} invited you to send your email campaigns with StudioApps Campaign.`}{' '}
          Choose your password to log in as <strong>{invite.email}</strong>.
        </p>
        {error && <Notice tone="error">{error}</Notice>}
        <Field label="Your name" value={name} onValue={setName} autoComplete="name" required />
        <Field label="Password" type="password" value={password} onValue={setPassword} autoComplete="new-password"
               hint={PASSWORD_HINT} required />
        {invite.kind === 'account' && (
          <Field label="Business or organisation" value={account} onValue={setAccount} autoComplete="organization"
                 hint="What to call your account. You can change it later." />
        )}
        <Button type="submit" variant="primary" busy={busy}>Get started</Button>
      </form>
    </Card>
  );
}
