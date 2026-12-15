-- Per-sender limit and browser confirmation for link sessions (src/patreon/link.ts).
-- Additive only: the Worker deployed before this migration keeps working with it applied.

-- Keyed, day-salted hash of the connecting network (HMAC-SHA256 with PATREON_ID_PEPPER over the IPv4 address or the
-- IPv6 /64), never the address itself. Cleared once the session has expired.
ALTER TABLE link_sessions ADD COLUMN source TEXT;
-- The short code shown in the app and in the browser; NULL for an app version that does not show one.
ALTER TABLE link_sessions ADD COLUMN user_code TEXT;
-- SHA-256 of the one-time token inside the confirmation page. New status: confirm (waiting for that page's button;
-- result_code then holds the outcome, linked | not_entitled).
ALTER TABLE link_sessions ADD COLUMN confirm_hash TEXT;
CREATE INDEX idx_link_sessions_source ON link_sessions (source) WHERE source IS NOT NULL;
