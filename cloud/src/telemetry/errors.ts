/**
 * POST /v1/errors/batch - opt-in structured error reports.
 *
 * Reports are grouped by a SERVER-computed fingerprint (any client value is
 * ignored): sha256(error_code | exception_type | first 5 "module:function"
 * frames). Line numbers are excluded so a code change does not split a group.
 *
 * Every identifier in a report is chosen by its sender, so new groups are limited per connecting network and UTC day
 * (`error_group_sources`, a keyed hash, see dailySourceHash). A report that would open one group too many is left out and
 * listed as `group_limit`; the rest of its batch is stored, and the answer stays 202 so the app does not retry it.
 */
import { schema, validateBatch } from "../contract";
import type { TelemetryEnv } from "../env";
import { failure, guardDb, json, secondsUntilNextUtcMidnight, utcDay } from "../http";
import { batchFailure, requestPrelude } from "./guard";
import { dailySourceHash, hmacHex, sha256Hex } from "./hash";
import { writeBatchAtomic } from "./store";

interface Frame {
  module: string;
  function?: string;
  line?: number;
}

interface Report {
  error_code: string;
  component: string;
  exception_type: string;
  frames: Frame[];
  count: number;
}

interface ErrorsBody {
  batch_id: string;
  diagnostic_id: string;
  app: { version: string };
  reports: Report[];
}

interface Group {
  fp: string;
  ec: string;
  comp: string;
  et: string;
  fr: string;
  occ: number;
}

const FINGERPRINT_FRAMES = 5;

/** New groups one sender (IPv4 address or IPv6 /64) may open per UTC day. */
export const SOURCE_NEW_GROUPS = 10;
/**
 * New groups per UTC day from all senders together. Above it a sender may still open one: a hard stop would let anybody
 * who fills it hide every real new error for the rest of the day.
 */
export const DAILY_NEW_GROUPS = 200;

export async function fingerprintOf(report: {
  error_code: string;
  exception_type: string;
  frames: { module: string; function?: string }[];
}): Promise<string> {
  const frames = report.frames
    .slice(0, FINGERPRINT_FRAMES)
    .map((f) => `${f.module}:${f.function ?? ""}`)
    .join(";");
  return sha256Hex(`${report.error_code}|${report.exception_type}|${frames}`);
}

const SQL_PRECHECK = `SELECT
  (SELECT 1 FROM ingest_batches WHERE batch_id = ?1 AND kind = 'errors') AS dup,
  (SELECT CASE WHEN reports_today_day = ?3 THEN reports_today ELSE 0 END
     FROM error_installs WHERE diag_hash = ?2) AS used`;

const SQL_BATCH_ROW = `INSERT INTO ingest_batches (batch_id, kind, day) VALUES (?1, 'errors', ?2)`;

const SQL_DIAG_INSTALL = `INSERT INTO error_installs (diag_hash, first_day, last_day, reports_today_day, reports_today)
VALUES (?1, ?2, ?2, ?2, ?3)
ON CONFLICT (diag_hash) DO UPDATE SET
  last_day = excluded.last_day,
  reports_today = CASE WHEN reports_today_day = excluded.reports_today_day
                       THEN reports_today + excluded.reports_today ELSE excluded.reports_today END,
  reports_today_day = excluded.reports_today_day`;

// A known group this sender has not reported today gains one sender. Runs before SQL_ADMIT records the sighting.
const SQL_COUNT_SENDER = `UPDATE error_groups SET senders = senders + 1
WHERE fingerprint IN (SELECT json_extract(value, '$.fp') FROM json_each(?1))
  AND NOT EXISTS (SELECT 1 FROM error_group_sources s
                  WHERE s.day = ?2 AND s.source = ?3 AND s.fingerprint = error_groups.fingerprint)`;

// Records the sighting of every group this request may touch: all known groups, and new ones while the limits allow.
// The limits are checked and used up in this one statement. The statements after it only handle groups recorded here.
const SQL_ADMIT = `INSERT OR IGNORE INTO error_group_sources (day, source, fingerprint, created)
SELECT ?2, ?3, fp, is_new
FROM (SELECT fp, is_new, SUM(is_new) OVER (ORDER BY pos) AS nth
      FROM (SELECT key AS pos, json_extract(value, '$.fp') AS fp,
                   NOT EXISTS (SELECT 1 FROM error_groups g WHERE g.fingerprint = json_extract(value, '$.fp')) AS is_new
            FROM json_each(?1)))
WHERE is_new = 0
   OR nth + (SELECT COUNT(*) FROM error_group_sources WHERE day = ?2 AND source = ?3 AND created = 1)
      <= CASE WHEN (SELECT COUNT(*) FROM error_group_sources WHERE day = ?2 AND created = 1) < ${DAILY_NEW_GROUPS}
              THEN ${SOURCE_NEW_GROUPS} ELSE 1 END`;

const ADMITTED = (source: string, day: string) =>
  `EXISTS (SELECT 1 FROM error_group_sources s
           WHERE s.day = ${day} AND s.source = ${source} AND s.fingerprint = json_extract(value, '$.fp'))`;

const SQL_ADMITTED = `SELECT fingerprint FROM error_group_sources
WHERE day = ?2 AND source = ?3 AND fingerprint IN (SELECT json_extract(value, '$.fp') FROM json_each(?1))`;

const SQL_GROUPS = `INSERT INTO error_groups
  (fingerprint, error_code, component, exception_type, frames, first_seen_day, last_seen_day,
   first_version, last_version, occurrences, senders)
SELECT json_extract(value, '$.fp'), json_extract(value, '$.ec'), json_extract(value, '$.comp'),
       json_extract(value, '$.et'), json_extract(value, '$.fr'), ?2, ?2, ?3, ?3,
       json_extract(value, '$.occ'), 1
FROM json_each(?1) WHERE ${ADMITTED("?4", "?2")}
ON CONFLICT (fingerprint) DO UPDATE SET
  frames = excluded.frames,
  first_seen_day = MIN(first_seen_day, excluded.first_seen_day),
  last_seen_day = MAX(last_seen_day, excluded.last_seen_day),
  last_version = excluded.last_version,
  occurrences = occurrences + excluded.occurrences`;

const SQL_GROUP_DAYS = `INSERT INTO error_group_days (fingerprint, day, app_version, occurrences)
SELECT json_extract(value, '$.fp'), ?2, ?3, json_extract(value, '$.occ')
FROM json_each(?1) WHERE ${ADMITTED("?4", "?2")}
ON CONFLICT (fingerprint, day, app_version) DO UPDATE SET occurrences = occurrences + excluded.occurrences`;

const SQL_GROUP_INSTALLS = `INSERT OR IGNORE INTO error_group_installs (fingerprint, diag_hash, day)
SELECT json_extract(value, '$.fp'), ?2, ?3 FROM json_each(?1) WHERE ${ADMITTED("?4", "?3")}`;

export async function handleErrorBatch(env: TelemetryEnv, request: Request, nowMs: number): Promise<Response> {
  const pre = await requestPrelude(env, request, { respectKillSwitch: true });
  if (!pre.ok) return pre.response;

  const result = validateBatch("errors", pre.body, nowMs);
  if (result.batchCode !== "ok") return batchFailure(result.batchCode);

  const body = pre.body as ErrorsBody;
  const accepted = result.accepted.length;
  if (accepted === 0) return json(202, { ok: true, accepted: 0, rejected: result.rejected });

  const db = env.TELEMETRY_DB;
  const today = utcDay(nowMs);
  const diagHash = await hmacHex(env.DIAGNOSTIC_PEPPER, "diagnostic", body.diagnostic_id);
  // Cloudflare always supplies the address; requests without one share a single budget.
  const source = (await dailySourceHash(env.DIAGNOSTIC_PEPPER, "error-source", request, today)) ?? "unknown";

  const state = await guardDb(() =>
    db.prepare(SQL_PRECHECK).bind(body.batch_id, diagHash, today).first<{ dup: number | null; used: number | null }>(),
  );
  if (state?.dup) return json(200, { ok: true, duplicate: true });

  const cap = schema.limits.error_daily_reports_per_install as number;
  if ((state?.used ?? 0) + accepted > cap) {
    return failure(429, "daily_cap", { "retry-after": String(secondsUntilNextUtcMidnight(nowMs)) });
  }

  // Merge reports sharing a fingerprint so each group is touched once per request.
  const groups = new Map<string, Group>();
  const fingerprints = new Map<number, string>();
  for (const i of result.accepted) {
    const r = body.reports[i] as Report;
    const fp = await fingerprintOf(r);
    fingerprints.set(i, fp);
    const existing = groups.get(fp);
    if (existing) {
      existing.occ += r.count;
      existing.fr = JSON.stringify(r.frames); // keep the latest frames (with line numbers)
    } else {
      groups.set(fp, {
        fp,
        ec: r.error_code,
        comp: r.component,
        et: r.exception_type,
        fr: JSON.stringify(r.frames),
        occ: r.count,
      });
    }
  }
  const groupsJson = JSON.stringify([...groups.values()]);
  const version = body.app.version;

  const outcome = await writeBatchAtomic(db, "errors", body.batch_id, [
    db.prepare(SQL_BATCH_ROW).bind(body.batch_id, today),
    db.prepare(SQL_DIAG_INSTALL).bind(diagHash, today, accepted),
    db.prepare(SQL_COUNT_SENDER).bind(groupsJson, today, source),
    db.prepare(SQL_ADMIT).bind(groupsJson, today, source),
    db.prepare(SQL_GROUPS).bind(groupsJson, today, version, source),
    db.prepare(SQL_GROUP_DAYS).bind(groupsJson, today, version, source),
    db.prepare(SQL_GROUP_INSTALLS).bind(groupsJson, diagHash, today, source),
    db.prepare(SQL_ADMITTED).bind(groupsJson, today, source),
  ]);
  if (outcome === "duplicate") return json(200, { ok: true, duplicate: true });
  const admitted = new Set((outcome.at(-1)?.results as { fingerprint: string }[]).map((row) => row.fingerprint));
  const refused = result.accepted.filter((i) => !admitted.has(fingerprints.get(i) as string));
  const rejected = [...result.rejected, ...refused.map((index) => ({ index, code: "group_limit" }))].sort((a, b) => a.index - b.index);
  return json(202, { ok: true, accepted: accepted - refused.length, rejected });
}
