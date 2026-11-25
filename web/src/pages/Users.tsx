/**
 * The people in this account, and their roles:
 *   Owner  runs the account: Settings, the sending service, the domain, and its people;
 *   User   writes and sends campaigns and looks after contacts and lists.
 * Everyone can see who's here; owners add, change and remove people.
 */

import { useState } from 'preact/hooks';
import { api, type AccountMember, type AuthStatus, type Role } from '../api';
import { useIsOwner, useSession } from '../session';
import { Button, describe, Field, formatDate, Loading, Notice, PageHeader, Select, useLoad, useSubmit } from '../ui';

const ROLES: Array<[Role, string]> = [
  ['user', 'User'],
  ['owner', 'Owner'],
];

export function Users() {
  const { session } = useSession();
  const owner = useIsOwner();
  const [users, reload] = useLoad(() => api<{ data: AccountMember[] }>('/users'));
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const act = async (work: () => Promise<unknown>) => {
    setError(null);
    try {
      await work();
      reload();
    } catch (e) {
      setError(describe(e));
    }
  };

  const remove = (user: AccountMember) => {
    if (!confirm(`Remove ${user.name || user.email} from ${session.account?.name ?? 'this account'}? They won't be able to open it any more.`)) return;
    void act(() => api(`/users/${user.id}`, 'DELETE'));
  };

  return (
    <>
      <PageHeader
        title="Users"
        intro={`The people in ${session.account?.name ?? 'this account'}. Owners look after Settings, the sending service and the people; users write and send campaigns and look after contacts and lists.`}
        actions={owner && !adding && <Button variant="primary" onClick={() => setAdding(true)}>Add a person</Button>}
      />
      {adding && <AddUser onDone={() => { setAdding(false); reload(); }} onCancel={() => setAdding(false)} />}
      {error && <Notice tone="error">{error}</Notice>}
      <Loading result={users}>
        {() =>
          users.state === 'ready' && (
            <table class="table">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Email</th>
                  <th>Role</th>
                  <th>Last login</th>
                  <th aria-label="Actions" />
                </tr>
              </thead>
              <tbody>
                {users.data.data.map((user) => (
                  <tr key={user.id}>
                    <td>{user.name || '—'}</td>
                    <td>{user.email}</td>
                    <td>
                      {owner ? (
                        <select class="role-select" aria-label={`Role for ${user.name || user.email}`} value={user.role}
                                onChange={(e) => {
                                  const role = e.currentTarget.value as Role;
                                  void act(() => api(`/users/${user.id}`, 'PATCH', { role }));
                                }}>
                          {ROLES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                        </select>
                      ) : (
                        user.role === 'owner' ? 'Owner' : 'User'
                      )}
                    </td>
                    <td>{formatDate(user.last_login_at)}</td>
                    <td class="table__actions">
                      {user.id === session.user.id ? (
                        <span class="muted small">You</span>
                      ) : owner ? (
                        <Button variant="danger" onClick={() => remove(user)}>Remove</Button>
                      ) : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )
        }
      </Loading>
    </>
  );
}

function AddUser({ onDone, onCancel }: { onDone: () => void; onCancel: () => void }) {
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [role, setRole] = useState<Role>('user');
  const [password, setPassword] = useState('');
  const [added, setAdded] = useState<string | null>(null);
  // With the install's email set up, people are invited by email to choose their own password.
  const [status] = useLoad(() => api<AuthStatus>('/auth/status'));
  const canEmail = status.state === 'ready' && status.data.email;
  const [how, setHow] = useState<'invite' | 'password'>('invite');
  const inviting = canEmail && how === 'invite';
  const { busy, error, onSubmit } = useSubmit(async () => {
    const result = await api<AccountMember & { new_login: boolean; invited: boolean }>('/users', 'POST', {
      name, email, role, password: inviting ? '' : password, invite: inviting,
    });
    if (result.invited) {
      setAdded(`Invitation sent to ${result.email}. The link works for 7 days; they'll appear here once they accept.`);
      setTimeout(onDone, 3000);
    } else if (result.new_login) {
      onDone();
    } else {
      setAdded(`${result.email} already had a login here, so they've simply been added${inviting ? ' and told by email' : ''}. Their password hasn't changed.`);
      setTimeout(onDone, 3000);
    }
  });
  return (
    <form class="card form-card" onSubmit={onSubmit}>
      <h2>Add a person</h2>
      {error && <Notice tone="error">{error}</Notice>}
      {added && <Notice tone="success">{added}</Notice>}
      <div class="form-grid">
        <Field label="Name" value={name} onValue={setName} required />
        <Field label="Email" type="email" value={email} onValue={setEmail} required />
      </div>
      <Select label="Role" value={role} onValue={(v) => setRole(v as Role)} options={ROLES}
              hint="Owners can change Settings, the sending service and the people. Users write and send campaigns." />
      {canEmail && (
        <Select label="How they get in" value={how} onValue={(v) => setHow(v as 'invite' | 'password')}
                options={[['invite', 'Email them an invitation to choose their password'], ['password', 'Give them a starting password myself']]} />
      )}
      {!inviting && (
        <Field
          label="Starting password"
          type="text"
          value={password}
          onValue={setPassword}
          autoComplete="off"
          hint="Only needed if they can't log in to this MailStudio yet. Pass it on to them privately; they can change it after logging in."
        />
      )}
      <div class="actions">
        <Button type="submit" variant="primary" busy={busy}>{inviting ? 'Send invitation' : 'Add'}</Button>
        <Button onClick={onCancel}>Cancel</Button>
      </div>
    </form>
  );
}
