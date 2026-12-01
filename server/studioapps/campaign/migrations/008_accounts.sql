-- 008 (0.9): logins, sessions and API keys moved to the main database, which knows every
-- account on the install. Each account's database keeps only its own data.

DROP TABLE IF EXISTS sessions;
DROP TABLE IF EXISTS users;
DROP TABLE IF EXISTS api_keys;
