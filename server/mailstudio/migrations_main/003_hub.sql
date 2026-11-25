-- 0.9 behind StudioHub. The hub signs people in and keeps the list of accounts; MailStudio
-- keeps its own rows for them, linked by the hub's ids. Unused when MailStudio runs alone.

-- A person from the hub. Someone who had a MailStudio login is linked to it by email.
ALTER TABLE users ADD COLUMN hub_user_id TEXT;
CREATE UNIQUE INDEX users_by_hub_id ON users (hub_user_id) WHERE hub_user_id IS NOT NULL;

-- The hub account's username, which names its folder: <hub data>/<username>/mail/.
ALTER TABLE accounts ADD COLUMN hub_username TEXT;
CREATE UNIQUE INDEX accounts_by_hub_username ON accounts (hub_username) WHERE hub_username IS NOT NULL;
