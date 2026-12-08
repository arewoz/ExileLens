-- Per-sender daily cap for support reports (src/telemetry/support.ts). `source` is a keyed, day-salted hash of the
-- connecting IP (HMAC-SHA256 with DIAGNOSTIC_PEPPER), never the address itself. The handler clears it once its UTC
-- day is over; the rest of the row is deleted after 7 days as before.
ALTER TABLE support_reports ADD COLUMN source TEXT;
CREATE INDEX idx_support_reports_day_source ON support_reports (day, source);
