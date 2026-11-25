/**
 * Accounts: the separate mailing setups on this install, each with its own contacts, lists,
 * campaigns, settings and sending service.
 *
 * `AllAccounts` is the install administrator's list (start, suspend, delete); `NoAccount`
 * is what someone sees with no account open; `AccountCard` (in Settings) lets an account's
 * owners rename or delete it.
 */

import { useState } from 'preact/hooks';
import { api, type AccountInfo, type AdminAccount, type Session } from '../api';
import { navigate } from '../router';
import { useSession } from '../session';
import { Button, CopyText, describe, Field, formatDate, Loading, Notice, PageHeader, Select, useLoad, useSubmit } from '../ui';

function size(bytes: number): string {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export function NoAccount() {
  const { session } = useSession();
  return (
    <>
      <PageHeader title="No account open" />
      <Notice>
        {session.accounts.length
          ? 'Choose an account from the menu at the top right.'
          : session.user.is_admin
            ? 'Start an account from “All accounts on this install”, in the menu at the top right.'
            : 'You’re not part of any account on this MailStudio. Ask an account’s owner to add you.'}
      </Notice>
    </>
  );
}

export function AllAccounts() {
  const { session, updateUser } = useSession();
  const [accounts, reload] = useLoad(() => api<{ data: AdminAccount[] }>('/admin/accounts'));
  const [name, setName] = useState('');
  const [error, setError] = useState<string | null>(null);
  const create = useSubmit(async () => {
    const next = await api<Session>('/admin/accounts', 'POST', { name });
    setName('');
    updateUser(next);
    navigate('/settings');
  });

  if (!session.user.is_admin) {
    return (
      <>
        <PageHeader title="Accounts" />
        <Notice>Only the person who runs this MailStudio can see every account.</Notice>
      </>
    );
  }

  const setStatus = async (account: AdminAccount, status: 'active' | 'suspended') => {
    setError(null);
    try {
      await api(`/admin/accounts/${account.id}`, 'PATCH', { status });
      reload();
    } catch (e) {
      setError(describe(e));
    }
  };

  const remove = async (account: AdminAccount) => {
    const typed = prompt(
      `Delete “${account.name}” and everything in it: contacts, lists, campaigns, reports, images and settings? ` +
        'This can’t be undone (a final backup is kept on the server).\n\nType the account’s name to confirm:',
    );
    if (typed === null) return;
    setError(null);
    try {
      await api(`/admin/accounts/${account.id}`, 'DELETE', { confirm: typed });
      updateUser(await api<Session>('/auth/me'));
      reload();
    } catch (e) {
      setError(describe(e));
    }
  };

  return (
    <>
      <PageHeader
        title="Accounts on this install"
        intro="Each account is a separate mailing setup with its own contacts, campaigns, settings and sending service. Only you can see this list."
      />
      <form class="card form-card" onSubmit={create.onSubmit}>
        <h2>Start an account</h2>
        <p class="muted">You’ll own it and it opens straight away. Add its people under Users.</p>
        {create.error && <Notice tone="error">{create.error}</Notice>}
        <div class="inline-form">
          <Field label="Name" value={name} onValue={setName} hint="Usually the business or club." required />
          <Button type="submit" variant="primary" busy={create.busy}>Start it</Button>
        </div>
      </form>
      <SignupCard />
      <InstallEmailCard />
      {error && <Notice tone="error">{error}</Notice>}
      <Loading result={accounts}>
        {() => accounts.state === 'ready' && (
          <div class="table-scroll"><table class="table">
            <thead>
              <tr>
                <th>Account</th>
                <th>Owners</th>
                <th class="num">People</th>
                <th class="num">Contacts</th>
                <th class="num">Campaigns</th>
                <th class="num">Space</th>
                <th>Started</th>
                <th aria-label="Actions" />
              </tr>
            </thead>
            <tbody>
              {accounts.data.data.map((account) => (
                <tr key={account.id}>
                  <td>
                    <strong>{account.name}</strong>
                    {account.status === 'suspended' && <span class="badge badge--warn">Suspended</span>}
                    <div class="muted small">{account.id}</div>
                  </td>
                  <td>{account.owners.join(', ') || '—'}</td>
                  <td class="num">{account.people}</td>
                  <td class="num">{account.contacts.toLocaleString()}</td>
                  <td class="num">{account.campaigns.toLocaleString()}</td>
                  <td class="num">{size(account.bytes)}</td>
                  <td>{formatDate(account.created_at)}</td>
                  <td class="table__actions">
                    {account.status === 'active'
                      ? <Button onClick={() => void setStatus(account, 'suspended')}>Suspend</Button>
                      : <Button onClick={() => void setStatus(account, 'active')}>Reactivate</Button>}
                    <Button variant="danger" onClick={() => void remove(account)}>Delete</Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table></div>
        )}
      </Loading>
      <p class="muted small">A suspended account can’t be opened and sends nothing, but people can still unsubscribe from its emails.</p>
    </>
  );
}

/** Settings → Account: the name, the public address, and deleting it. Owners only. */
export function AccountCard() {
  const { updateUser } = useSession();
  const [info, reload] = useLoad(() => api<AccountInfo>('/account'));
  return (
    <Loading result={info}>
      {() => info.state === 'ready' && <AccountForm info={info.data} onSaved={async () => {
        reload();
        updateUser(await api<Session>('/auth/me'));
      }} />}
    </Loading>
  );
}

function AccountForm({ info, onSaved }: { info: AccountInfo; onSaved: () => Promise<void> }) {
  const { updateUser } = useSession();
  const [name, setName] = useState(info.name);
  const [saved, setSaved] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [typed, setTyped] = useState('');
  const rename = useSubmit(async () => {
    setSaved(false);
    await api('/account', 'PATCH', { name });
    await onSaved();
    setSaved(true);
  });
  const remove = useSubmit(async () => {
    const next = await api<Session>('/account', 'DELETE', { confirm: typed });
    updateUser(next);
    navigate('/campaigns');
  });

  return (
    <section class="card form-card">
      <h2>Account</h2>
      <p class="muted">This account has its own contacts, lists, campaigns, settings and sending service, kept
        apart from any other account on this MailStudio.</p>
      <form onSubmit={rename.onSubmit}>
        {rename.error && <Notice tone="error">{rename.error}</Notice>}
        {saved && <Notice tone="success">Saved.</Notice>}
        <div class="inline-form">
          <Field label="Account name" value={name} onValue={setName} required />
          <Button type="submit" busy={rename.busy}>Rename</Button>
        </div>
      </form>
      <p class="muted small">Public pages (sign-up forms, unsubscribe, web versions) are at</p>
      <CopyText text={info.public_base} />
      <details class="danger-details" open={confirming} onToggle={(e) => setConfirming((e.currentTarget as HTMLDetailsElement).open)}>
        <summary>Delete this account</summary>
        <form onSubmit={remove.onSubmit}>
          <Notice tone="error">
            Everything in it goes for good: contacts, lists, campaigns, reports, images and settings. People in it
            can’t open it any more. The server keeps one final backup for its administrator.
          </Notice>
          {remove.error && <Notice tone="error">{remove.error}</Notice>}
          <Field label={`Type “${info.name}” to confirm`} value={typed} onValue={setTyped} autoComplete="off" required />
          <Button type="submit" variant="danger" busy={remove.busy} disabled={typed.trim().toLowerCase() !== info.name.trim().toLowerCase()}>
            Delete account
          </Button>
        </form>
      </details>
    </section>
  );
}

// ---------------------------------------------------------------------------
// Sign-up and the install's own email (administrator)

type SignupMode = 'closed' | 'invite' | 'open';

const MODES: Array<[SignupMode, string]> = [
  ['closed', 'Closed: only people account owners add'],
  ['invite', 'By invitation: people you invite start their own account'],
  ['open', 'Open: anyone can sign up, after confirming their email'],
];

function SignupCard() {
  const [state, reload] = useLoad(() => api<{ mode: SignupMode; email: boolean }>('/admin/signup'));
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [email, setEmail] = useState('');
  const [name, setName] = useState('');
  const [invited, setInvited] = useState<string | null>(null);
  const invite = useSubmit(async () => {
    setInvited(null);
    const reply = await api<{ email: string }>('/admin/invitations', 'POST', { email, name });
    setInvited(reply.email);
    setEmail('');
    setName('');
  });

  const choose = async (mode: SignupMode) => {
    setSaved(false);
    setError(null);
    try {
      await api('/admin/signup', 'PUT', { mode });
      reload();
      setSaved(true);
    } catch (e) {
      setError(describe(e));
    }
  };

  return (
    <section class="card form-card">
      <h2>Sign-up</h2>
      <Loading result={state}>
        {() => state.state === 'ready' && (
          <>
            {!state.data.email && <Notice>Set up this MailStudio’s email below first: sign-ups and invitations are confirmed by email.</Notice>}
            {error && <Notice tone="error">{error}</Notice>}
            {saved && <Notice tone="success">Saved.</Notice>}
            <Select label="Who can sign up" value={state.data.mode} onValue={(v) => void choose(v as SignupMode)} options={MODES}
                    hint="Open sign-up suits a demo site. Each new sign-up gets an account of their own." />
            {state.data.email && (
              <form onSubmit={invite.onSubmit}>
                <h3>Invite someone to start an account</h3>
                {invite.error && <Notice tone="error">{invite.error}</Notice>}
                {invited && <Notice tone="success">Invitation sent to {invited}. The link works for 7 days.</Notice>}
                <div class="inline-form">
                  <Field label="Their email" type="email" value={email} onValue={setEmail} required />
                  <Field label="Their name" value={name} onValue={setName} />
                  <Button type="submit" busy={invite.busy}>Send invitation</Button>
                </div>
              </form>
            )}
          </>
        )}
      </Loading>
    </section>
  );
}

interface InstallEmail {
  host: string;
  port: number;
  username: string;
  password_set: boolean;
  security: 'starttls' | 'tls' | 'none';
  from_name: string;
  from_email: string;
  configured: boolean;
}

function InstallEmailCard() {
  const [config] = useLoad(() => api<InstallEmail>('/admin/email'));
  return (
    <section class="card form-card">
      <h2>This MailStudio’s email</h2>
      <p class="muted">An SMTP server for sign-up confirmations, password resets and invitations. It’s separate from each
        account’s sending service: an ordinary mailbox from your email provider is plenty.</p>
      <Loading result={config}>{() => config.state === 'ready' && <InstallEmailForm config={config.data} />}</Loading>
    </section>
  );
}

function InstallEmailForm({ config }: { config: InstallEmail }) {
  const [host, setHost] = useState(config.host);
  const [port, setPort] = useState(String(config.port));
  const [security, setSecurity] = useState<string>(config.security);
  const [username, setUsername] = useState(config.username);
  const [password, setPassword] = useState('');
  const [fromName, setFromName] = useState(config.from_name);
  const [fromEmail, setFromEmail] = useState(config.from_email);
  const [message, setMessage] = useState<string | null>(null);
  const [testing, setTesting] = useState(false);
  const save = useSubmit(async () => {
    setMessage(null);
    await api('/admin/email', 'PUT', {
      host, port: Number(port) || 587, security, username, password: password || null, from_name: fromName, from_email: fromEmail,
    });
    setPassword('');
    setMessage('Saved.');
  });
  const test = async () => {
    setTesting(true);
    setMessage(null);
    try {
      const reply = await api<{ sent_to: string }>('/admin/email/test', 'POST');
      setMessage(`Test sent to ${reply.sent_to}.`);
    } catch (e) {
      setMessage(describe(e));
    } finally {
      setTesting(false);
    }
  };
  return (
    <form onSubmit={save.onSubmit}>
      {save.error && <Notice tone="error">{save.error}</Notice>}
      {message && <Notice tone={message.startsWith('Test sent') || message === 'Saved.' ? 'success' : 'error'}>{message}</Notice>}
      <div class="form-grid">
        <Field label="SMTP server" value={host} onValue={setHost} placeholder="smtp.example.com" />
        <Field label="Port" type="number" value={port} onValue={setPort} />
      </div>
      <Select label="Security" value={security} onValue={setSecurity}
              options={[['starttls', 'STARTTLS (ports 587, 2525)'], ['tls', 'TLS (port 465)'], ['none', 'None']]} />
      <div class="form-grid">
        <Field label="Username" value={username} onValue={setUsername} autoComplete="off" />
        <Field label="Password" type="password" value={password} onValue={setPassword} autoComplete="new-password"
               placeholder={config.password_set ? 'Saved (type to replace)' : ''} />
      </div>
      <div class="form-grid">
        <Field label="From name" value={fromName} onValue={setFromName} />
        <Field label="From address" type="email" value={fromEmail} onValue={setFromEmail} placeholder="hello@yourdomain.com" />
      </div>
      <div class="actions">
        <Button type="submit" variant="primary" busy={save.busy}>Save</Button>
        <Button busy={testing} onClick={() => void test()}>Send me a test</Button>
      </div>
    </form>
  );
}
