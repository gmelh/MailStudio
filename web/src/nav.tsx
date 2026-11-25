/**
 * The app bar across the top of every signed-in screen: the logo, the main sections, the
 * setup reminder, the account switcher and your login. Everything is one click away.
 * Settings and the setup reminder are for the account's owners.
 */

import { useEffect, useRef, useState } from 'preact/hooks';
import { api, type Session, type SetupStatus } from './api';
import { Link, navigate, usePath } from './router';
import { useIsOwner, useSession } from './session';
import { useTheme } from './theme';
import { HUB } from './studio';

export const NAV = [
  { href: '/campaigns', label: 'Campaigns' },
  { href: '/contacts', label: 'Contacts' },
  { href: '/lists', label: 'Lists' },
  { href: '/settings', label: 'Settings', owners: true },
  // Behind StudioHub, people are looked after in the hub.
  ...(HUB ? [] : [{ href: '/users', label: 'Users' }]),
];

/** Fired when a setup step may have changed, so the reminder's count updates. */
export const setupChanged = new EventTarget();

/** The logo. As a link it goes to Campaigns, the app's home. */
export function Brand({ link = false }: { link?: boolean }) {
  const mark = (
    <>
      ✉ <span class="brand__accent">Mail</span>Studio
    </>
  );
  return link
    ? <Link href="/campaigns" class="brand brand--link">{mark}</Link>
    : <div class="brand">{mark}</div>;
}

export function AppBar() {
  const path = usePath();
  const { session, signOut } = useSession();
  const owner = useIsOwner();
  const [theme, setTheme] = useTheme();
  const toggleTheme = () => setTheme(theme === 'dark' ? 'light' : 'dark');
  const current = (href: string) => path === href || path.startsWith(`${href}/`);

  return (
    <header class="app-bar">
      <Brand link />
      <nav aria-label="Main" class="app-bar__nav">
        {NAV.filter((item) => owner || !item.owners).map((item) => (
          <Link key={item.href} href={item.href} class={`app-bar__link${current(item.href) ? ' is-active' : ''}`}
                aria-current={current(item.href) ? 'page' : undefined}>
            {item.label}
          </Link>
        ))}
      </nav>
      {owner && <SetupNudge active={path === '/setup'} />}
      <div class="app-bar__user">
        <AccountMenu />
        {!HUB && (
          <Link href="/account" class={`app-bar__link${path === '/account' ? ' is-active' : ''}`}
                aria-current={path === '/account' ? 'page' : undefined}>
            {session.user.name || session.user.email}
          </Link>
        )}
        <button type="button" class="app-bar__link app-bar__button" onClick={toggleTheme}
                aria-label={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
                title={theme === 'dark' ? 'Light mode' : 'Dark mode'}>
          {theme === 'dark' ? '☀' : '☾'}
        </button>
        {/* Behind StudioHub, its bar has the account menu and Sign out. */}
        {!HUB && (
          <button type="button" class="app-bar__link app-bar__button" onClick={() => void signOut()}>
            Log out
          </button>
        )}
      </div>
    </header>
  );
}

/** "Finish setting up · 3 of 7" until everything's done. */
function SetupNudge({ active }: { active: boolean }) {
  const [status, setStatus] = useState<SetupStatus | null>(null);
  useEffect(() => {
    const load = () => void api<SetupStatus>('/setup').then(setStatus).catch(() => undefined);
    load();
    setupChanged.addEventListener('change', load);
    return () => setupChanged.removeEventListener('change', load);
  }, []);
  if (!status || status.complete) return null;
  const done = status.steps.filter((s) => s.done).length;
  return (
    <Link href="/setup" class={`setup-nudge${active ? ' is-active' : ''}`} aria-current={active ? 'page' : undefined}>
      <strong>Finish setting up</strong>
      <span>{done} of {status.steps.length} done</span>
    </Link>
  );
}

/** The open account, and a menu to switch to another (or, for the install's administrator,
 * to see every account and start a new one). Shown when there's more than one account to
 * choose from, or for the administrator. */
function AccountMenu() {
  const { session, updateUser } = useSession();
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const path = usePath();

  useEffect(() => setOpen(false), [path]);
  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent) => { if (!box.current?.contains(event.target as Node)) setOpen(false); };
    const escape = (event: KeyboardEvent) => { if (event.key === 'Escape') setOpen(false); };
    document.addEventListener('mousedown', close);
    document.addEventListener('keydown', escape);
    return () => { document.removeEventListener('mousedown', close); document.removeEventListener('keydown', escape); };
  }, [open]);

  if (session.accounts.length < 2 && !session.user.is_admin) {
    return session.account ? <span class="app-bar__account" title="Your account">{session.account.name}</span> : null;
  }

  const switchTo = async (id: string) => {
    setError(null);
    try {
      const next = await api<Session>(`/accounts/${id}/open`, 'POST');
      setOpen(false);
      updateUser(next);
      navigate('/campaigns');
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  return (
    <div class="account-menu" ref={box}>
      <button type="button" class="app-bar__link app-bar__button account-menu__button" aria-haspopup="menu"
              aria-expanded={open} onClick={() => setOpen(!open)} title="Switch account">
        {session.account?.name ?? 'No account open'}<span class="account-menu__caret" aria-hidden="true">▾</span>
      </button>
      {open && (
        <div class="account-menu__panel" role="menu">
          <p class="account-menu__heading">Your accounts</p>
          {session.accounts.map((account) => (
            <button key={account.id} type="button" role="menuitemradio" aria-checked={account.id === session.account?.id}
                    class={`account-menu__item${account.id === session.account?.id ? ' is-current' : ''}`}
                    disabled={account.status !== 'active'}
                    onClick={() => void switchTo(account.id)}>
              <span>{account.name}</span>
              <span class="account-menu__role">{account.status !== 'active' ? 'Suspended' : account.role === 'owner' ? 'Owner' : 'User'}</span>
            </button>
          ))}
          {session.accounts.length === 0 && <p class="muted small account-menu__empty">None yet.</p>}
          {session.user.is_admin && (
            <Link href="/accounts" class="account-menu__item account-menu__link">
              All accounts on this install…
            </Link>
          )}
          {error && <p class="account-menu__error" role="alert">{error}</p>}
        </div>
      )}
    </div>
  );
}
