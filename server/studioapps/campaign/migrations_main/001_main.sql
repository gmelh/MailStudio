-- The main database (0.9): who can log in, the accounts on this install and who belongs to
-- each, sessions and API keys. Each account's own data (contacts, lists, campaigns,
-- settings) lives in its own database under accounts/<account id>/.

CREATE TABLE users (
    id              TEXT PRIMARY KEY,
    email           TEXT NOT NULL UNIQUE,  -- normalised to lower case
    name            TEXT NOT NULL DEFAULT '',
    password_hash   TEXT NOT NULL,         -- scrypt$<n>$<r>$<p>$<salt>$<hash>
    is_admin        INTEGER NOT NULL DEFAULT 0,  -- runs the install: sees every account
    created_at      TEXT NOT NULL,
    last_login_at   TEXT,
    last_account_id TEXT                   -- opened on the next login
);

-- An account is one customer of the install: a business, a club, an agency. Its data sits
-- in its own folder, so it can be backed up, moved or deleted as a whole.
CREATE TABLE accounts (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended')),
    legacy     INTEGER NOT NULL DEFAULT 0,  -- carried over from a single-account install
    created_at TEXT NOT NULL,
    created_by TEXT
);

-- Owners run an account: its settings, sending service, domain and people.
-- Users write and send campaigns and look after contacts and lists.
CREATE TABLE account_members (
    account_id TEXT NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
    user_id    TEXT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    role       TEXT NOT NULL CHECK (role IN ('owner', 'user')),
    created_at TEXT NOT NULL,
    PRIMARY KEY (account_id, user_id)
);
CREATE INDEX account_members_by_user ON account_members (user_id);

-- The session cookie holds a random token; only its SHA-256 is stored here.
CREATE TABLE sessions (
    token_hash   TEXT PRIMARY KEY,
    user_id      TEXT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    account_id   TEXT REFERENCES accounts (id) ON DELETE SET NULL,  -- the account open in this session
    csrf_token   TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);
CREATE INDEX sessions_by_user ON sessions (user_id);
CREATE INDEX sessions_by_expiry ON sessions (expires_at);

CREATE TABLE api_keys (
    id           TEXT PRIMARY KEY,
    account_id   TEXT NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,  -- a key works on one account
    name         TEXT NOT NULL,
    prefix       TEXT NOT NULL,
    key_hash     TEXT NOT NULL UNIQUE,
    scopes       TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at   TEXT
);

-- Install-wide settings (sign-up rules and email arrive in 0.9.1).
CREATE TABLE settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
