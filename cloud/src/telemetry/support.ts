/**
 * POST /v1/support/report - a support package the user chose to send from the Diagnostics page.
 *
 * The desktop app sends the same reviewed, sanitized ZIP it can export locally (multipart: `meta` JSON + `bundle` file).
 * The Worker does not open or store the ZIP: it checks size and format, applies the caps and forwards it as an
 * attachment to the maintainer's Discord channel. D1 keeps only the client's random report id and the UTC day
 * (daily cap, idempotent retries), deleted after 7 days. For the per-sender cap it also keeps, for the current UTC
 * day only, HMAC-SHA256(DIAGNOSTIC_PEPPER, "support-source:<day>:<ip>"): keyed, so it cannot be reversed without the
 * secret, and salted with the day, so two days cannot be linked; it is cleared once the day is over. No IP address,
 * user agent or diagnostic id is stored.
 *
 * Off unless a Discord webhook is configured (SUPPORT_WEBHOOK_URL, else ERROR_ALERT_WEBHOOK_URL);
 * SUPPORT_REPORTS_ENABLED = "false" is the kill switch.
 */
import type { TelemetryEnv } from "../env";
import { failure, guardDb, json, secondsUntilNextUtcMidnight, unavailable, utcDay } from "../http";
import { clean, isDiscordWebhook } from "./alerts";
import { hmacHex } from "./hash";
import { supportBundleProblem } from "./zipcheck";

/** The desktop caps a bundle at 5 MiB; Discord webhooks accept up to 10 MiB per message. */
export const SUPPORT_MAX_BUNDLE_BYTES = 5 * 1024 * 1024;
/** Whole multipart request (bundle + meta + boundaries). */
export const SUPPORT_MAX_REQUEST_BYTES = SUPPORT_MAX_BUNDLE_BYTES + 64 * 1024;
/** Reports accepted per UTC day across all users: a bound on what an abusive client can push into the channel. */
export const SUPPORT_DAILY_CAP = 40;
/** Reports accepted per UTC day from one sender (keyed hash of the connecting IP, see above). */
export const SUPPORT_SOURCE_DAILY_CAP = 3;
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
    return !(await env.RL_INGEST.limit({ key: request.headers.get("cf-connecting-ip") ?? "unknown" })).success;
  } catch {
    return false; // a limiter outage fails open; the daily cap still applies
  }
}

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
  const ip = request.headers.get("cf-connecting-ip");
  const source = ip ? (await hmacHex(env.DIAGNOSTIC_PEPPER, "support-source", `${today}:${ip}`)).slice(0, 32) : null;
  const state = await guardDb(() =>
    db
      .prepare(
        `SELECT (SELECT 1 FROM support_reports WHERE report_id = ?1) AS dup,
                (SELECT COUNT(*) FROM support_reports WHERE day = ?2) AS used,
                (SELECT COUNT(*) FROM support_reports WHERE day = ?2 AND source = ?3) AS mine`,
      )
      .bind(meta.report_id, today, source)
      .first<{ dup: number | null; used: number; mine: number }>(),
  );
  if (state?.dup) return json(200, { ok: true, duplicate: true, reference });
  const retryTomorrow = { "retry-after": String(secondsUntilNextUtcMidnight(nowMs)) };
  if ((state?.used ?? 0) >= SUPPORT_DAILY_CAP) return failure(429, "daily_cap", retryTomorrow);
  if (source && (state?.mine ?? 0) >= SUPPORT_SOURCE_DAILY_CAP) return failure(429, "source_daily_cap", retryTomorrow);
  // Claim the slot before forwarding, so parallel uploads cannot pass the cap; released again if Discord refuses.
  await guardDb(() =>
    db.batch([
      db
        .prepare("INSERT OR IGNORE INTO support_reports (report_id, day, source) VALUES (?1, ?2, ?3)")
        .bind(meta.report_id, today, source),
      db.prepare("DELETE FROM support_reports WHERE day < ?1").bind(utcDay(nowMs - KEEP_DAYS * DAY_MS)),
      db.prepare("UPDATE support_reports SET source = NULL WHERE day < ?1 AND source IS NOT NULL").bind(today),
    ]),
  );

  const note = meta.note?.trim() ? clean(meta.note, SUPPORT_NOTE_MAX) : "(no note)";
  const filename = `exilelens-report-${reference}.zip`;
  const outgoing = new FormData();
  outgoing.append(
    "payload_json",
    JSON.stringify({
      content: `Support report ${reference} from ExileLens ${clean(meta.app_version, 20)}\n${note}`,
      allowed_mentions: { parse: [] },
      attachments: [{ id: 0, filename }],
    }),
  );
  outgoing.append("files[0]", new Blob([bytes], { type: "application/zip" }), filename);

  let ok = false;
  try {
    ok = (await fetcher(webhook, { method: "POST", body: outgoing })).ok;
  } catch {
    ok = false;
  }
  if (!ok) {
    await guardDb(() => db.prepare("DELETE FROM support_reports WHERE report_id = ?1").bind(meta.report_id).run());
    return failure(502, "forward_failed", { "retry-after": "300" });
  }
  return json(202, { ok: true, reference });
}
