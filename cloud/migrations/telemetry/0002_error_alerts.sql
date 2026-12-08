-- Owner error-group alerts (src/telemetry/alerts.ts): how many occurrences of a group were already posted.
-- Groups that existed before this migration count as already alerted, so turning alerts on does not post the backlog.
ALTER TABLE error_groups ADD COLUMN alerted_occurrences INTEGER NOT NULL DEFAULT 0;
UPDATE error_groups SET alerted_occurrences = occurrences;
