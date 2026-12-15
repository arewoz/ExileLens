-- Limits that do not rest on identifiers the sender picks (src/telemetry/errors.ts, alerts.ts, support.ts).
-- Additive only: the Worker deployed before this migration keeps working with it applied.

-- Which senders reported which error group today. `source` is a keyed, day-salted hash of the connecting network
-- (HMAC-SHA256 with DIAGNOSTIC_PEPPER over the IPv4 address or the IPv6 /64), never the address itself, and is not
-- linked to a diagnostic id. `created` = 1 when this sender opened the group. Retention: the current UTC day.
CREATE TABLE error_group_sources (
  day TEXT NOT NULL,
  source TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  created INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, source, fingerprint)
);
CREATE INDEX idx_error_group_sources_created ON error_group_sources (day) WHERE created = 1;

-- Distinct senders per group, summed over days, and how many of them were already posted as an alert.
ALTER TABLE error_groups ADD COLUMN senders INTEGER NOT NULL DEFAULT 0;
ALTER TABLE error_groups ADD COLUMN alerted_senders INTEGER NOT NULL DEFAULT 0;

-- Support reports above the daily total wait here until a scheduled run forwards them.
-- support_reports.queued: 0 = forwarded at once, 1 = waiting, 2 = forwarded from the queue.
ALTER TABLE support_reports ADD COLUMN queued INTEGER NOT NULL DEFAULT 0;
CREATE INDEX idx_support_reports_waiting ON support_reports (report_id) WHERE queued = 1;

-- The sanitized support ZIP (base64) and what is posted with it. Deleted when forwarded, at the latest after 7 days.
CREATE TABLE support_queue (
  id INTEGER PRIMARY KEY,
  report_id TEXT NOT NULL UNIQUE,
  day TEXT NOT NULL,
  app_version TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  attempts INTEGER NOT NULL DEFAULT 0,
  bundle TEXT NOT NULL
);
