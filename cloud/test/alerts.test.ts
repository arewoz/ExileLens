import { beforeEach, describe, expect, it } from "vitest";
import { telemetryEnv } from "../src/env";
import { ALERT_MAX_GROUPS, buildAlertMessage, clean, isDiscordWebhook, runErrorAlerts, whereFrames } from "../src/telemetry/alerts";
import { all, db, makeEnv, resetDb } from "./helpers";

beforeEach(resetDb);

const HOOK = "https://discord.com/api/webhooks/123/test-token";
const env = (url: string | undefined = HOOK) => telemetryEnv(makeEnv(url === undefined ? {} : { ERROR_ALERT_WEBHOOK_URL: url }));

async function group(fp: string, occurrences: number, alerted: number, code = "EL-CHK-013", installs: string[] = []) {
  await db
    .prepare(
      `INSERT INTO error_groups (fingerprint, error_code, component, exception_type, frames, first_seen_day, last_seen_day,
         first_version, last_version, occurrences, alerted_occurrences)
       VALUES (?1, ?2, 'CHK', 'Failure', ?3, '2026-10-01', '2026-10-03', '1.0.0', '1.1.0', ?4, ?5)`,
    )
    .bind(fp, code, JSON.stringify([{ module: "exilelens.app.controller_items", function: "_fail", line: 595 }]), occurrences, alerted)
    .run();
  for (const h of installs) {
    await db.prepare("INSERT INTO error_group_installs (fingerprint, diag_hash, day) VALUES (?1, ?2, '2026-10-03')").bind(fp, h).run();
  }
}

function recorder(status = 204) {
  const calls: { url: string; body: Record<string, unknown> }[] = [];
  const fetcher = (async (url: string, init: RequestInit) => {
    calls.push({ url, body: JSON.parse(String(init.body)) });
    return new Response(null, { status });
  }) as unknown as typeof fetch;
  return { calls, fetcher };
}

describe("error-group alerts", () => {
  it("are off without a Discord webhook URL and never touch the database", async () => {
    await group("a", 3, 0);
    const { calls, fetcher } = recorder();
    expect(await runErrorAlerts(env(undefined), fetcher)).toEqual({ status: "disabled", groups: 0, queries: 0 });
    expect(await runErrorAlerts(env("https://example.com/api/webhooks/1/x"), fetcher)).toMatchObject({ status: "disabled" });
    expect(calls).toEqual([]);
    expect(isDiscordWebhook("https://discordapp.com/api/webhooks/1/x")).toBe(true);
  });

  it("post new and growing groups once, then stay quiet until a group grows again", async () => {
    await group("old", 10, 10);
    await group("grow", 12, 5, "EL-BLD-002");
    await group("new", 3, 0, "EL-CHK-013", ["h1", "h2"]);
    const { calls, fetcher } = recorder();

    expect(await runErrorAlerts(env(), fetcher)).toEqual({ status: "sent", groups: 2, queries: 2 });
    expect(calls).toHaveLength(1);
    expect(calls[0]!.url).toBe(HOOK);
    const body = calls[0]!.body as { content: string; embeds: { title: string; description: string; fields: { name: string; value: string }[] }[]; allowed_mentions: unknown };
    expect(body.allowed_mentions).toEqual({ parse: [] });
    expect(body.embeds.map((e) => e.title)).toEqual(["EL-CHK-013 · Failure", "EL-BLD-002 · Failure"]); // new groups first
    expect(body.embeds[0]!.description).toContain("New error group");
    expect(body.embeds[1]!.description).toContain("+7 since the last alert");
    expect(body.embeds[0]!.fields.find((f) => f.name.startsWith("Installs"))!.value).toBe("2");
    expect(body.embeds[0]!.fields.find((f) => f.name.startsWith("Where"))!.value).toBe("exilelens.app.controller\\_items:\\_fail line 595");

    const marked = await all<{ fingerprint: string; alerted_occurrences: number }>(
      "SELECT fingerprint, alerted_occurrences FROM error_groups ORDER BY fingerprint",
    );
    expect(marked).toEqual([
      { fingerprint: "grow", alerted_occurrences: 12 },
      { fingerprint: "new", alerted_occurrences: 3 },
      { fingerprint: "old", alerted_occurrences: 10 },
    ]);

    expect(await runErrorAlerts(env(), fetcher)).toEqual({ status: "nothing_new", groups: 0, queries: 1 });
    expect(calls).toHaveLength(1);
  });

  it("mark nothing when Discord refuses the post, so the next run retries", async () => {
    await group("new", 3, 0);
    const { fetcher } = recorder(429);
    expect(await runErrorAlerts(env(), fetcher)).toMatchObject({ status: "post_failed", groups: 1 });
    expect(await all("SELECT alerted_occurrences FROM error_groups")).toEqual([{ alerted_occurrences: 0 }]);
    const throwing = (async () => {
      throw new Error("network");
    }) as unknown as typeof fetch;
    expect(await runErrorAlerts(env(), throwing)).toMatchObject({ status: "post_failed" });
  });

  it("post at most one message of ten groups and say how many wait", async () => {
    for (let i = 0; i < ALERT_MAX_GROUPS + 3; i++) await group(`g${String(i).padStart(2, "0")}`, 1, 0);
    const { calls, fetcher } = recorder();
    expect(await runErrorAlerts(env(), fetcher)).toMatchObject({ status: "sent", groups: ALERT_MAX_GROUPS });
    expect((calls[0]!.body.embeds as unknown[]).length).toBe(ALERT_MAX_GROUPS);
    expect(String(calls[0]!.body.content)).toContain(`showing ${ALERT_MAX_GROUPS} of ${ALERT_MAX_GROUPS + 3}`);
    expect(await runErrorAlerts(env(), fetcher)).toMatchObject({ status: "sent", groups: 3 });
  });

  it("send client text only as escaped, bounded literal text", () => {
    expect(clean("**bold** @everyone `x`", 200)).toBe("\\*\\*bold\\*\\* \\@everyone \\`x\\`");
    expect(clean("a".repeat(50), 10)).toBe(`${"a".repeat(9)}…`);
    expect(clean("", 10)).toBe("-");
    const frames = JSON.stringify([{ module: "a", function: "f", line: 1 }, { module: "b" }, { module: "c" }, { module: "d" }]);
    expect(whereFrames(frames)).toBe("a:f line 1\nb\nc");
    expect(whereFrames("not json")).toBe("-");
    const message = buildAlertMessage([]);
    expect(message.embeds).toEqual([]);
  });
});
