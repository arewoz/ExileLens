/**
 * Error-group alerts for the project owner: once per scheduled run, post the error groups that are new or have grown since the
 * last alert to a Discord channel through an incoming webhook.
 *
 * Only aggregates leave the Worker: error code, component, exception type, the first normalised frames (module:function), app
 * versions, occurrence counts, the number of distinct diagnostic installs and of distinct senders. No hashed id, batch id or
 * client value other than those catalogued fields is ever sent.
 *
 * Order: new groups and growing groups take turns, so a flood of one kind cannot push the other out of the message. Within
 * each kind, the groups with the most senders (connecting networks, see errors.ts) since the last alert come first: that is
 * the only count here a sender cannot make up. Among new groups with equally many, the one waiting longest comes first.
 *
 * Off unless the optional secret ERROR_ALERT_WEBHOOK_URL holds a Discord webhook URL. A failed post marks nothing, so the next
 * run retries the same groups. Budget: at most 2 D1 queries and 1 subrequest per run.
 */
import type { TelemetryEnv } from "../env";

/** Discord allows at most 10 embeds per message. */
export const ALERT_MAX_GROUPS = 10;

const WEBHOOK_PREFIXES = ["https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/"];

const SQL_PENDING = `SELECT g.fingerprint, g.error_code, g.component, g.exception_type, g.frames, g.first_seen_day,
       g.last_seen_day, g.first_version, g.last_version, g.occurrences, g.alerted_occurrences,
       g.senders, g.senders - g.alerted_senders AS new_senders,
       (SELECT COUNT(DISTINCT i.diag_hash) FROM error_group_installs i WHERE i.fingerprint = g.fingerprint) AS installs,
       COUNT(*) OVER () AS pending
FROM error_groups g
WHERE g.occurrences > g.alerted_occurrences
ORDER BY ROW_NUMBER() OVER (
           PARTITION BY g.alerted_occurrences = 0
           ORDER BY g.senders - g.alerted_senders DESC, CASE WHEN g.alerted_occurrences = 0 THEN g.first_seen_day END,
                    g.occurrences - g.alerted_occurrences DESC, g.fingerprint),
         g.alerted_occurrences
LIMIT ${ALERT_MAX_GROUPS}`;

// Marks exactly the counts that were posted, so occurrences that arrive between the SELECT and this UPDATE alert next run.
const SQL_MARK = `UPDATE error_groups
SET alerted_occurrences = (SELECT json_extract(value, '$.occ') FROM json_each(?1) WHERE json_extract(value, '$.fp') = fingerprint),
    alerted_senders = (SELECT json_extract(value, '$.snd') FROM json_each(?1) WHERE json_extract(value, '$.fp') = fingerprint)
WHERE fingerprint IN (SELECT json_extract(value, '$.fp') FROM json_each(?1))`;

export interface PendingGroup {
  fingerprint: string;
  error_code: string;
  component: string;
  exception_type: string;
  frames: string;
  first_seen_day: string;
  last_seen_day: string;
  first_version: string;
  last_version: string;
  occurrences: number;
  alerted_occurrences: number;
  senders: number;
  new_senders: number;
  installs: number;
  pending: number;
}

export interface AlertResult {
  status: "disabled" | "nothing_new" | "sent" | "post_failed";
  groups: number;
  queries: number;
}

export function isDiscordWebhook(url: string | undefined): url is string {
  return typeof url === "string" && WEBHOOK_PREFIXES.some((prefix) => url.startsWith(prefix));
}

/** Literal text for Discord: one line, bounded length, markdown escaped (mentions are off through allowed_mentions). */
export function clean(value: unknown, max: number): string {
  const text = String(value ?? "").replace(/\s+/g, " ").trim();
  const cut = text.length > max ? `${text.slice(0, max - 1)}…` : text;
  return cut ? cut.replace(/[\\`*_~|>#<@[\]()]/g, "\\$&") : "-";
}

/** Number of innermost frames shown per group: enough to tell call sites of a generic failure apart. */
export const ALERT_FRAMES = 3;

export function whereFrames(frames: string): string {
  try {
    const parsed = JSON.parse(frames) as { module?: unknown; function?: unknown; line?: unknown }[];
    const shown = parsed.slice(0, ALERT_FRAMES).map((f) => {
      const name = f.function ? `${String(f.module)}:${String(f.function)}` : String(f.module);
      return clean(typeof f.line === "number" ? `${name} line ${f.line}` : name, 160);
    });
    return shown.length ? shown.join("\n") : "-";
  } catch {
    return "-";
  }
}

export function buildAlertMessage(groups: PendingGroup[]): Record<string, unknown> {
  const total = groups[0]?.pending ?? groups.length;
  const fresh = groups.filter((g) => g.alerted_occurrences === 0).length;
  const more = total > groups.length ? ` (showing ${groups.length} of ${total}; the rest follow next run)` : "";
  const embeds = groups.map((g) => {
    const isNew = g.alerted_occurrences === 0;
    const versions = g.first_version === g.last_version ? g.first_version : `${g.first_version} → ${g.last_version}`;
    return {
      title: clean(`${g.error_code} · ${g.exception_type}`, 200),
      description: isNew
        ? `New error group, ${g.occurrences} occurrence(s)`
        : `+${g.occurrences - g.alerted_occurrences} since the last alert, ${g.occurrences} in total`,
      color: isNew ? 0xd9534f : 0xf0ad4e,
      fields: [
        { name: "Component", value: clean(g.component, 40), inline: true },
        { name: "Version", value: clean(versions, 60), inline: true },
        { name: "Installs (60 days)", value: String(g.installs), inline: true },
        { name: "Senders since the last alert", value: String(g.new_senders), inline: true },
        { name: "Seen", value: clean(`${g.first_seen_day} → ${g.last_seen_day}`, 60), inline: true },
        { name: "Where (innermost first)", value: whereFrames(g.frames), inline: false },
      ],
    };
  });
  return {
    content: clean(`ExileLens error reports: ${fresh} new, ${groups.length - fresh} growing${more}`, 300),
    embeds,
    allowed_mentions: { parse: [] },
  };
}

export async function runErrorAlerts(env: TelemetryEnv, fetcher: typeof fetch = fetch): Promise<AlertResult> {
  const url = env.ERROR_ALERT_WEBHOOK_URL;
  if (!isDiscordWebhook(url)) return { status: "disabled", groups: 0, queries: 0 };
  const db = env.TELEMETRY_DB;
  const rows = (await db.prepare(SQL_PENDING).all<PendingGroup>()).results ?? [];
  if (rows.length === 0) return { status: "nothing_new", groups: 0, queries: 1 };

  let ok = false;
  try {
    const response = await fetcher(url, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(buildAlertMessage(rows)),
    });
    ok = response.ok;
  } catch {
    ok = false;
  }
  if (!ok) return { status: "post_failed", groups: rows.length, queries: 1 };

  const posted = JSON.stringify(rows.map((g) => ({ fp: g.fingerprint, occ: g.occurrences, snd: g.senders })));
  await db.prepare(SQL_MARK).bind(posted).run();
  return { status: "sent", groups: rows.length, queries: 2 };
}
