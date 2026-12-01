/** First run: the install's administrator and their first account. Shown only while nobody can log in. */

import { useState } from 'preact/hooks';
import { api, type Session } from '../api';
import { Brand } from '../nav';
import { Button, Field, Notice, useSubmit } from '../ui';

export function Setup({ onDone }: { onDone: (session: Session) => void }) {
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [account, setAccount] = useState('');
  const { busy, error, onSubmit } = useSubmit(async () => {
    onDone(await api<Session>('/auth/setup', 'POST', { name, email, password, account }));
  });

  return (
    <main class="auth">
      <form class="card auth__card" onSubmit={onSubmit}>
        <Brand />
        <h1>Welcome to StudioApps Campaign</h1>
        <p class="muted">Set up your login and your first account. You'll run this install, and can add other
          people, and other accounts, later.</p>
        {error && <Notice tone="error">{error}</Notice>}
        <Field label="Your name" value={name} onValue={setName} autoComplete="name" required />
        <Field label="Email" type="email" value={email} onValue={setEmail} autoComplete="email" required />
        <Field
          label="Password"
          type="password"
          value={password}
          onValue={setPassword}
          autoComplete="new-password"
          hint="At least 10 characters. A few random words works well."
          required
        />
        <Field
          label="Business or organisation"
          value={account}
          onValue={setAccount}
          autoComplete="organization"
          hint="The name of your first account. You can change it later."
        />
        <Button type="submit" variant="primary" busy={busy}>
          Create account
        </Button>
      </form>
    </main>
  );
}
