-- 0.9.1: signing up, resetting a forgotten password, and invitations, all by emailed link.

-- A link sent by email. Only its hash is kept; each works once, until it expires.
CREATE TABLE email_tokens (
    token_hash  TEXT PRIMARY KEY,
    purpose     TEXT NOT NULL CHECK (purpose IN ('verify', 'reset', 'invite')),
    email       TEXT NOT NULL,
    user_id     TEXT REFERENCES users (id) ON DELETE CASCADE,
    data        TEXT NOT NULL DEFAULT '{}',   -- JSON: what the link is for
    created_by  TEXT,
    created_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL,
    used_at     TEXT
);
CREATE INDEX email_tokens_by_email ON email_tokens (email, purpose);
