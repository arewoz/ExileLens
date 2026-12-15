/**
 * POST /v1/support/report - a support package the user chose to send from the Diagnostics page.
 *
 * The desktop app sends the same reviewed, sanitized ZIP it can export locally (multipart: `meta` JSON + `bundle` file).
 * The Worker does not open the ZIP: it checks size and format, applies the caps and forwards it as an attachment to the
 * maintainer's Discord channel. D1 keeps only the client's random report id and the UTC day (daily cap, idempotent
 * retries), deleted after 7 days. For the per-sender cap it also keeps, for the current UTC day only, a keyed hash of the
 * connecting network (`dailySourceHash`): it cannot be reversed without the secret, two days cannot be linked, and it is
 * cleared once the day is over. No IP address, user agent or diagnostic id is stored.
 *
 * The daily total is a pace, not a wall: otherwise a few networks could use it up and nobody else could report a problem
 * that day. Above it the ZIP waits in `support_queue` and hourly runs forward a few at a time. That is the only case in
 * which the file is stored, so it applies only to an app that tells its user so: such an app sends the header
 * `x-exilelens-support-queue: 1`. Older apps get `429 daily_cap`, as before.
 *
 * Off unless a Discord webhook is configured (SUPPORT_WEBHOOK_URL, else ERROR_ALERT_WEBHOOK_URL);
 * SUPPORT_REPORTS_ENABLED = "false" is the kill switch.
 */
import type { TelemetryEnv } from "../env";
import { StorageUnavailable, clientNetwork, failure, guardDb, json, secondsUntilNextUtcMidnight, unavailable, utcDay } from "../http";
import { clean, isDiscordWebhook } from "./alerts";
import { dailySourceHash } from "./hash";
import { supportBundleProblem } from "./zipcheck";

/** The desktop caps a bundle at 5 MiB; Discord webhooks accept up to 10 MiB per message. */
export const SUPPORT_MAX_BUNDLE_BYTES = 5 * 1024 * 1024;
/** Whole multipart request (bundle + meta + boundaries). */
export const SUPPORT_MAX_REQUEST_BYTES = SUPPORT_MAX_BUNDLE_BYTES + 64 * 1024;
/** Reports forwarded at once per UTC day across all users; the ones above it wait in the queue. */
export const SUPPORT_DAILY_CAP = 40;
/** Reports accepted per UTC day from one sender (IPv4 address or IPv6 /64), waiting ones included. */
export const SUPPORT_SOURCE_DAILY_CAP = 3;
/** Reports that may wait at the same time. With the size limit below: at most 70 MB of the Free plan's 500 MB. */
export const SUPPORT_QUEUE_MAX = 50;
/** Waiting reports forwarded per hourly run: a full queue is empty after about a day. */
export const SUPPORT_QUEUE_PER_RUN = 2;
/** D1 allows 2 MB per row and base64 adds a third. The app's packages are far smaller (its log tail is at most 256 KiB). */
export const SUPPORT_QUEUE_MAX_BUNDLE_BYTES = 1024 * 1024;
export const SUPPORT_NOTE_MAX = 500;
const KEEP_DAYS = 7;
const DAY_MS = 86_400_000;

const UUID4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const VERSION = /^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}(?:[a-z]{1,2}[0-9]{0,3})?$/;

interface Meta {
  schema: 1;
  report_id: string;
  app_version: string;
  note?: string;
}

function parseMeta(raw: unknown): Meta | null {
  if (typeof raw !== "string" || raw.length > 4096) return null;
  let value: unknown;
  try {
    value = JSON.parse(raw);
  } catch {
    return null;
  }
  if (typeof value !== "object" || value === null) return null;
  const m = value as Record<string, unknown>;
  if (m.schema !== 1) return null;
  if (typeof m.report_id !== "string" || !UUID4.test(m.report_id)) return null;
  if (typeof m.app_version !== "string" || !VERSION.test(m.app_version)) return null;
  if (m.note !== undefined && (typeof m.note !== "string" || m.note.length > SUPPORT_NOTE_MAX)) return null;
  for (const key of Object.keys(m)) if (!["schema", "report_id", "app_version", "note"].includes(key)) return null;
  return m as unknown as Meta;
}

function webhookOf(env: TelemetryEnv): string | null {
  if (isDiscordWebhook(env.SUPPORT_WEBHOOK_URL)) return env.SUPPORT_WEBHOOK_URL;
  if (isDiscordWebhook(env.ERROR_ALERT_WEBHOOK_URL)) return env.ERROR_ALERT_WEBHOOK_URL;
  return null;
}

async function rateLimited(env: TelemetryEnv, request: Request): Promise<boolean> {
  if (!env.RL_INGEST) return false;
  try {
    return !(await env.RL_INGEST.limit({ key: clientNetwork(request) ?? "unknown" })).success;
  } catch {
    return false; // a limiter outage fails open; the daily cap still applies
  }
}

function toBase64(bytes: Uint8Array): string {
  let binary = "";
  for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
  return btoa(binary);
}

/** Post one report to Discord. False when Discord refused it or could not be reached. */
async function forward(
  webhook: string,
  report: { report_id: string; app_version: string; note: string },
  bytes: Uint8Array,
  fetcher: typeof fetch,
): Promise<boolean> {
  const reference = report.report_id.slice(0, 8);
  const filename = `exilelens-report-${reference}.zip`;
  const outgoing = new FormData();
  outgoing.append(
    "payload_json",
    JSON.stringify({
      content: `Support report ${reference} from ExileLens ${clean(report.app_version, 20)}\n${report.note}`,
      allowed_mentions: { parse: [] },
      attachments: [{ id: 0, filename }],
    }),
  );
  outgoing.append("files[0]", new Blob([bytes], { type: "application/zip" }), filename);
  try {
    return (await fetcher(webhook, { method: "POST", body: outgoing })).ok;
  } catch {
    return false;
  }
}

/** Forget sender hashes of past days and everything older than a week. At most 3 D1 queries. */
export async function cleanUpSupport(env: TelemetryEnv, nowMs: number): Promise<void> {
  const db = env.TELEMETRY_DB;
  const oldest = utcDay(nowMs - KEEP_DAYS * DAY_MS);
  await db.batch([
    db.prepare("DELETE FROM support_reports WHERE day < ?1").bind(oldest),
    db.prepare("DELETE FROM support_queue WHERE day < ?1").bind(oldest),
    db.prepare("UPDATE support_reports SET source = NULL WHERE day < ?1 AND source IS NOT NULL").bind(utcDay(nowMs)),
  ]);
}

/**
 * Forward the next waiting reports; returns how many Discord accepted. A refused one moves behind the others and is tried
 * again until it is a week old. At most 1 + 2 * SUPPORT_QUEUE_PER_RUN D1 queries.
 */
export async function deliverQueuedReports(env: TelemetryEnv, fetcher: typeof fetch = fetch): Promise<number> {
  const webhook = webhookOf(env);
  if (!webhook || env.SUPPORT_REPORTS_ENABLED === "false") return 0;
  const db = env.TELEMETRY_DB;
  const waiting = await db
    .prepare(`SELECT report_id, app_version, note, bundle FROM support_queue ORDER BY attempts, id LIMIT ${SUPPORT_QUEUE_PER_RUN}`)
    .all<{ report_id: string; app_version: string; note: string; bundle: string }>();
  let delivered = 0;
  for (const report of waiting.results) {
    const bytes = Uint8Array.from(atob(report.bundle), (c) => c.charCodeAt(0));
    if (await forward(webhook, report, bytes, fetcher)) {
      delivered += 1;
      await db.batch([
        db.prepare("DELETE FROM support_queue WHERE report_id = ?1").bind(report.report_id),
        db.prepare("UPDATE support_reports SET queued = 2 WHERE report_id = ?1").bind(report.report_id),
      ]);
    } else {
      await db.prepare("UPDATE support_queue SET attempts = attempts + 1 WHERE report_id = ?1").bind(report.report_id).run();
    }
  }
  return delivered;
}

// The caps are checked and the slot is taken in this one statement, so parallel uploads cannot pass them. No row comes back
// when the report id is known already or a cap is reached.
const SQL_CLAIM = `INSERT OR IGNORE INTO support_reports (report_id, day, source, queued)
SELECT ?1, ?2, ?3, used >= ${SUPPORT_DAILY_CAP}
FROM (SELECT (SELECT COUNT(*) FROM support_reports WHERE day = ?2 AND queued = 0) AS used,
             (SELECT COUNT(*) FROM support_reports WHERE day = ?2 AND source = ?3) AS mine,
             (SELECT COUNT(*) FROM support_reports WHERE queued = 1) AS waiting)
WHERE mine < ${SUPPORT_SOURCE_DAILY_CAP}
  AND (used < ${SUPPORT_DAILY_CAP} OR (?4 = 1 AND waiting < ${SUPPORT_QUEUE_MAX}))
RETURNING queued`;

const SQL_REFUSED = `SELECT
  (SELECT 1 FROM support_reports WHERE report_id = ?1) AS dup,
  (SELECT COUNT(*) FROM support_reports WHERE day = ?2 AND source = ?3) AS mine`;

export async function handleSupportReport(
  env: TelemetryEnv,
  request: Request,
  nowMs: number,
  fetcher: typeof fetch = fetch,
): Promise<Response> {
  if (env.SUPPORT_REPORTS_ENABLED === "false") return unavailable("support_disabled");
  const webhook = webhookOf(env);
  if (!webhook) return unavailable("not_configured");
  if (await rateLimited(env, request)) return failure(429, "rate_limited", { "retry-after": "60" });

  const contentType = request.headers.get("content-type") ?? "";
  if (!contentType.toLowerCase().startsWith("multipart/form-data")) return failure(415, "unsupported_media_type");
  const declared = Number(request.headers.get("content-length") ?? "NaN");
  if (!Number.isFinite(declared) || declared <= 0) return failure(411, "length_required");
  if (declared > SUPPORT_MAX_REQUEST_BYTES) return failure(413, "payload_too_large");

  let form: FormData;
  try {
    form = await request.formData();
  } catch {
    return failure(400, "invalid_body");
  }
  const meta = parseMeta(form.get("meta"));
  if (!meta) return failure(400, "invalid_meta");
  const bundle = form.get("bundle");
  if (!(bundle instanceof Blob) || bundle.size === 0) return failure(400, "invalid_bundle");
  if (bundle.size > SUPPORT_MAX_BUNDLE_BYTES) return failure(413, "payload_too_large");
  const bytes = new Uint8Array(await bundle.arrayBuffer());
  if (supportBundleProblem(bytes)) return failure(400, "invalid_bundle");

  const db = env.TELEMETRY_DB;
  const today = utcDay(nowMs);
  const reference = meta.report_id.slice(0, 8);
  const source = await dailySourceHash(env.DIAGNOSTIC_PEPPER, "support-source", request, today);
  const note = meta.note?.trim() ? clean(meta.note, SUPPORT_NOTE_MAX) : "(no note)";
  const mayWait = request.headers.get("x-exilelens-support-queue") === "1" && bytes.length <= SUPPORT_QUEUE_MAX_BUNDLE_BYTES;

  // Before the claim: a failure after it would leave a report that counts as sent and never was.
  await guardDb(() => cleanUpSupport(env, nowMs));
  const claimed = await guardDb(() =>
    db.prepare(SQL_CLAIM).bind(meta.report_id, today, source, mayWait ? 1 : 0).first<{ queued: number }>(),
  );
  if (claimed === null) {
    const why = await guardDb(() =>
      db.prepare(SQL_REFUSED).bind(meta.report_id, today, source).first<{ dup: number | null; mine: number }>(),
    );
    if (why?.dup) return json(200, { ok: true, duplicate: true, reference });
    const code = (why?.mine ?? 0) >= SUPPORT_SOURCE_DAILY_CAP ? "source_daily_cap" : "daily_cap";
    return failure(429, code, { "retry-after": String(secondsUntilNextUtcMidnight(nowMs)) });
  }
  const release = () => guardDb(() => db.prepare("DELETE FROM support_reports WHERE report_id = ?1").bind(meta.report_id).run());

  if (claimed.queued) {
    try {
      await db
        .prepare("INSERT INTO support_queue (report_id, day, app_version, note, bundle) VALUES (?1, ?2, ?3, ?4, ?5)")
        .bind(meta.report_id, today, meta.app_version, note, toBase64(bytes))
        .run();
    } catch {
      await release();
      throw new StorageUnavailable();
    }
    return json(202, { ok: true, reference, queued: true });
  }

  if (!(await forward(webhook, { ...meta, note }, bytes, fetcher))) {
    await release();
    return failure(502, "forward_failed", { "retry-after": "300" });
  }
  return json(202, { ok: true, reference });
}
