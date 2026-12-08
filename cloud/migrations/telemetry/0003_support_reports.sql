-- User-sent support reports (src/telemetry/support.ts). Only the client's random report id and the UTC day are kept:
-- enough for the daily cap and to answer a retried upload once. Rows are deleted after 7 days by the handler itself.
CREATE TABLE support_reports (
  report_id TEXT PRIMARY KEY,
  day TEXT NOT NULL
);
CREATE INDEX idx_support_reports_day ON support_reports (day);
