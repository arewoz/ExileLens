/**
 * Scheduled maintenance: (1) aggregate the last complete days into metrics_daily, then
 * (2) delete data past retention. Aggregation ALWAYS runs before deletion.
 *
 * Free-plan budget: a Worker invocation may issue at most 50 D1 queries, so the
 * whole run is capped by `maxQueries` (default 45). Deletes are bounded
 * (2000 rows per statement, at most 25 rounds) and round-robin across tables so
 * every table makes progress each run; leftovers are picked up by the next run.
 */
import { schema } from "../contract";
import type { TelemetryEnv } from "../env";
import { utcDay } from "../http";
import { runErrorAlerts } from "./alerts";
import { cleanUpSupport, deliverQueuedReports } from "./support";

const DAY_MS = 86_400_000;
export const DELETE_CHUNK = 2000;
export const MAX_ROUNDS = 25;
export const DEFAULT_MAX_QUERIES = 45;

/**
 * How many complete days every nightly run counts. The app sends events late (its queue waits for the next start) and
 * the service accepts them up to `max_event_age_hours` after they happened; one more day covers what arrived since
 * the previous run. A night that did not run is made up for by the next one in the same way.
 */
export const AGGREGATE_DAYS = Math.ceil((schema.limits.max_event_age_hours as number) / 24) + 1;

/**
 * One aggregate for all counted days at once, so the number of queries does not depend on the number of days.
 * ?1 is a JSON array of UTC days. A stored value only ever grows: late events add to it, and an installation that
 * asked to be forgotten does not change numbers that were already counted (they are anonymous).
 */
const aggregate = (select: string): string =>
  `INSERT INTO metrics_daily (day, metric, dim, value) ${select}
   ON CONFLICT (day, metric, dim) DO UPDATE SET value = MAX(value, excluded.value)`;

/** One number per day, 0 for a quiet day. `count` is a scalar subquery that uses `d.value` as the day. */
const perDay = (metric: string, count: string): string =>
  aggregate(`SELECT d.value, '${metric}', '', (${count}) FROM json_each(?1) d WHERE true`);

/** One number per day and dimension; nothing for a quiet day. */
const perDim = (metric: string, dim: string, value: string, from: string): string =>
  aggregate(`SELECT e.day, '${metric}', ${dim}, ${value} FROM ${from}
   AND e.day IN (SELECT value FROM json_each(?1)) GROUP BY e.day, ${dim}`);

const events = (event: string): string => `telemetry_events e WHERE e.event = '${event}'`;
const BUCKETS = "telemetry_events e, json_each(e.props, '$.buckets') b";
const OUTCOME = "json_extract(e.props, '$.outcome')";
const starts = (previous: string): string =>
  `SELECT COUNT(*) FROM ${events("app_started")} AND e.day = d.value
     AND json_extract(e.props, '$.previous_session') = '${previous}'`;
const installsWith = (event: string): string =>
  `SELECT COUNT(DISTINCT e.install_hash) FROM ${events(event)} AND e.day = d.value`;

/** All aggregates for the days in ?1. Running them again with the same rows changes nothing. */
export const AGGREGATE_SQL: readonly string[] = [
  perDay("active_installs", "SELECT COUNT(*) FROM telemetry_install_days WHERE day = d.value"),
  perDay("new_installs", "SELECT COUNT(*) FROM telemetry_installs WHERE first_day = d.value"),
  perDim("app_version_active", "e.app_version", "COUNT(*)", "telemetry_install_days e WHERE true"),
  perDim("events_by_name", "e.event", "COUNT(*)", "telemetry_events e WHERE true"),
  perDim(
    "item_checks_by_verdict",
    "json_extract(b.value, '$.verdict')",
    "SUM(json_extract(b.value, '$.n'))",
    `${BUCKETS} WHERE e.event = 'item_checks_summary'`,
  ),
  perDay(
    "item_checks_total",
    `SELECT COALESCE(SUM(json_extract(b.value, '$.n')), 0) FROM ${BUCKETS}
     WHERE e.day = d.value AND e.event = 'item_checks_summary'`,
  ),
  perDay("item_check_active_installs", installsWith("item_checks_summary")),
  perDay("analyze_build_active_installs", installsWith("analyze_build_completed")),
  perDay("unexpected_session_end", starts("unexpected")),
  perDay("clean_session_end", starts("clean")),
  perDim("analyze_build_by_outcome", OUTCOME, "COUNT(*)", events("analyze_build_completed")),
  perDim("update_install_by_outcome", OUTCOME, "COUNT(*)", events("update_install_completed")),
  perDim("update_download_by_outcome", OUTCOME, "COUNT(*)", events("update_download_completed")),
];

/** UTC day string `days` days before `nowMs`. */
export function daysAgo(nowMs: number, days: number): string {
  return utcDay(nowMs - days * DAY_MS);
}

/** UTC day string `months` calendar months before `nowMs` (day-of-month clamped). */
export function monthsAgo(nowMs: number, months: number): string {
  const d = new Date(nowMs);
  const y = d.getUTCFullYear();
  const m = d.getUTCMonth() - months;
  const daysInTarget = new Date(Date.UTC(y, m + 1, 0)).getUTCDate();
  return utcDay(Date.UTC(y, m, Math.min(d.getUTCDate(), daysInTarget)));
}

interface RetentionRule {
  table: string;
  column: string;
  cutoff: (nowMs: number) => string;
}

/** Rows whose `column` is strictly older than `cutoff` are deleted. */
export function retentionRules(): RetentionRule[] {
  const r = schema.retention;
  return [
    // Sender hashes live for one UTC day. First in the list, so even a run that exhausts its budget deletes them.
    { table: "error_group_sources", column: "day", cutoff: (n) => utcDay(n) },
    { table: "ingest_batches", column: "day", cutoff: (n) => daysAgo(n, 7) },
    { table: "telemetry_events", column: "day", cutoff: (n) => daysAgo(n, r.raw_events_days) },
    { table: "telemetry_install_days", column: "day", cutoff: (n) => daysAgo(n, r.install_activity_days) },
    { table: "telemetry_installs", column: "last_day", cutoff: (n) => monthsAgo(n, r.aggregates_months) },
    { table: "metrics_daily", column: "day", cutoff: (n) => monthsAgo(n, r.aggregates_months) },
    { table: "error_group_installs", column: "day", cutoff: (n) => daysAgo(n, r.error_install_links_days) },
    { table: "error_group_days", column: "day", cutoff: (n) => monthsAgo(n, r.aggregates_months) },
    { table: "error_groups", column: "last_seen_day", cutoff: (n) => monthsAgo(n, r.error_groups_months) },
    { table: "error_installs", column: "last_day", cutoff: (n) => monthsAgo(n, r.aggregates_months) },
  ];
}

export interface MaintenanceOptions {
  /** Aggregate the last AGGREGATE_DAYS complete days (default true). */
  aggregate?: boolean;
  /** Apply retention (default true). */
  retention?: boolean;
  /** D1 query budget for the whole run (Free plan: 50 per invocation). */
  maxQueries?: number;
}

export interface MaintenanceResult {
  /** The newest aggregated day. */
  aggregatedDay: string | null;
  deleted: Record<string, number>;
  queries: number;
}

export async function runMaintenance(
  env: TelemetryEnv,
  nowMs: number,
  options: MaintenanceOptions = {},
): Promise<MaintenanceResult> {
  const db = env.TELEMETRY_DB;
  const maxQueries = options.maxQueries ?? DEFAULT_MAX_QUERIES;
  const result: MaintenanceResult = { aggregatedDay: null, deleted: {}, queries: 0 };

  if (options.aggregate !== false) {
    const days = Array.from({ length: AGGREGATE_DAYS }, (_, i) => daysAgo(nowMs, i + 1));
    await db.batch(AGGREGATE_SQL.map((sql) => db.prepare(sql).bind(JSON.stringify(days))));
    result.queries += AGGREGATE_SQL.length;
    result.aggregatedDay = daysAgo(nowMs, 1);
  }

  if (options.retention !== false) {
    const rules = retentionRules();
    const active = new Set(rules.map((r) => r.table));
    for (let round = 0; round < MAX_ROUNDS && active.size > 0; round++) {
      for (const rule of rules) {
        if (!active.has(rule.table)) continue;
        // Aggregation (if any) is already done; the first round may use the whole budget.
        if (result.queries >= maxQueries) return result;
        const res = await db
          .prepare(
            `DELETE FROM ${rule.table} WHERE rowid IN
               (SELECT rowid FROM ${rule.table} WHERE ${rule.column} < ?1 LIMIT ${DELETE_CHUNK})`,
          )
          .bind(rule.cutoff(nowMs))
          .run();
        result.queries += 1;
        const changes = res.meta.changes ?? 0;
        result.deleted[rule.table] = (result.deleted[rule.table] ?? 0) + changes;
        if (changes < DELETE_CHUNK) active.delete(rule.table);
      }
    }
  }
  return result;
}

/**
 * Scheduled entry point. The heavy job (aggregate + retention) runs at 03:xx UTC;
 * other hours only run a small retention pass so backlogs drain without a big
 * burst. Never throws: the next trigger continues retention, the next night also counts the days a failed one missed.
 */
export async function runScheduled(env: TelemetryEnv, scheduledTimeMs: number): Promise<void> {
  const heavy = new Date(scheduledTimeMs).getUTCHours() === 3;
  const started = Date.now();
  try {
    const res = await runMaintenance(env, scheduledTimeMs, heavy ? {} : { aggregate: false, maxQueries: 20 });
    console.log(
      JSON.stringify({ route: "scheduled", status: 200, ms: Date.now() - started, code: heavy ? "heavy" : "light", queries: res.queries }),
    );
  } catch {
    console.log(JSON.stringify({ route: "scheduled", status: 500, ms: Date.now() - started, code: "maintenance_failed" }));
  }
  // Separate try: a failed maintenance pass must not stop alerts, and a failed alert never touches maintenance.
  // Budget: maintenance uses at most 45 (heavy) or 20 (light) queries, alerts at most 2, support 3 + 5 in light
  // hours only, under the Free plan's 50.
  try {
    const alert = await runErrorAlerts(env);
    if (alert.status !== "disabled") {
      console.log(JSON.stringify({ route: "scheduled_alerts", status: alert.status === "post_failed" ? 502 : 200, code: alert.status, groups: alert.groups }));
    }
  } catch {
    console.log(JSON.stringify({ route: "scheduled_alerts", status: 500, code: "alerts_failed" }));
  }
  if (heavy) return;
  try {
    await cleanUpSupport(env, scheduledTimeMs);
    const delivered = await deliverQueuedReports(env);
    if (delivered > 0) console.log(JSON.stringify({ route: "scheduled_support", status: 200, code: "delivered", reports: delivered }));
  } catch {
    console.log(JSON.stringify({ route: "scheduled_support", status: 500, code: "support_failed" }));
  }
}
