import { beforeEach, describe, expect, it } from "vitest";
import { telemetryEnv } from "../src/env";
import { clientNetwork } from "../src/http";
import { ALERT_MAX_GROUPS, runErrorAlerts } from "../src/telemetry/alerts";
import { DAILY_NEW_GROUPS, SOURCE_NEW_GROUPS } from "../src/telemetry/errors";
import { runMaintenance } from "../src/telemetry/maintenance";
import { NOW, TODAY, all, count, db, dumpAll, errorBatch, errorReport, makeEnv, resetDb, send, uuid4, workerAt } from "./helpers";

const PATH = "/v1/errors/batch";
const DAY_MS = 86_400_000;

beforeEach(resetDb);

/** A report whose group nobody has seen before. */
const fresh = (name: string, over: Record<string, unknown> = {}) =>
  errorReport({ frames: [{ module: "exilelens.fake", function: name }], count: 1, ...over });

/** One batch from `ip`; every call uses a new diagnostic id, as an abusive client would. */
const report = (ip: string, reports: unknown[], over: Parameters<typeof send>[1] = {}) =>
  send(PATH, { body: errorBatch({ diagnostic_id: uuid4(), reports }), headers: { "cf-connecting-ip": ip }, ...over });

const request = (ip: string) => new Request("https://api.test/", { headers: { "cf-connecting-ip": ip } });

describe("clientNetwork", () => {
  it("is the IPv4 address, or the /64 of an IPv6 address", () => {
    expect(clientNetwork(request("203.0.113.7"))).toBe("203.0.113.7");
    expect(clientNetwork(request("::ffff:203.0.113.7"))).toBe("203.0.113.7");
    expect(clientNetwork(request("2001:db8:1:2:aaaa::1"))).toBe("2001:db8:1:2::/64");
    expect(clientNetwork(request("2001:0DB8:0001:0002:0:0:0:9"))).toBe("2001:db8:1:2::/64");
    expect(clientNetwork(request("2001:db8::1"))).toBe("2001:db8:0:0::/64");
    expect(clientNetwork(request("2001:db8:1:3::1"))).not.toBe(clientNetwork(request("2001:db8:1:2::1")));
    expect(clientNetwork(new Request("https://api.test/"))).toBeNull();
  });
});

describe("new error groups per sender", () => {
  it("stop at the daily limit even when the sender changes its diagnostic id; known groups still count", async () => {
    const ip = "203.0.113.7";
    for (let i = 0; i < SOURCE_NEW_GROUPS; i++) expect((await report(ip, [fresh(`f${i}`)])).status).toBe(202);
    const res = await report(ip, [fresh("f0"), fresh("one_too_many")]);
    expect(res.status).toBe(202); // accepted in part: a released app must not retry the batch for ever
    expect(await res.json()).toEqual({ ok: true, accepted: 1, rejected: [{ index: 1, code: "group_limit" }] });
    expect(await count("error_groups")).toBe(SOURCE_NEW_GROUPS);
    const rows = await all<{ occurrences: number }>("SELECT occurrences FROM error_groups ORDER BY occurrences DESC");
    expect(rows[0]!.occurrences).toBe(2);
    // Nothing about the refused group is kept in any table.
    expect(await count("error_group_days")).toBe(SOURCE_NEW_GROUPS);
    expect(await dumpAll()).not.toContain("one_too_many");
  });

  it("count within one batch, and let another network and the next day through", async () => {
    const many = Array.from({ length: SOURCE_NEW_GROUPS + 2 }, (_, i) => fresh(`f${i}`));
    const res = (await (await report("203.0.113.7", many)).json()) as { accepted: number; rejected: { index: number; code: string }[] };
    expect(res.accepted).toBe(SOURCE_NEW_GROUPS);
    expect(res.rejected.map((r) => r.index)).toEqual([SOURCE_NEW_GROUPS, SOURCE_NEW_GROUPS + 1]);
    expect(await (await report("198.51.100.9", [fresh("other")])).json()).toMatchObject({ accepted: 1 });
    const t = { first_t: "2026-10-04T10:00Z", last_t: "2026-10-04T10:00Z" };
    const next = await report("203.0.113.7", [fresh("tomorrow", t)], { fetcher: workerAt(NOW + DAY_MS) });
    expect(await next.json()).toMatchObject({ accepted: 1 });
  });

  it("treat one IPv6 /64 as one sender", async () => {
    for (let i = 0; i < SOURCE_NEW_GROUPS; i++) await report(`2001:db8:1:2::${i + 1}`, [fresh(`f${i}`)]);
    expect(await (await report("2001:db8:1:2:ffff::1", [fresh("x")])).json()).toMatchObject({ accepted: 0 });
    expect(await (await report("2001:db8:1:3::1", [fresh("x")])).json()).toMatchObject({ accepted: 1 });
  });

  it("hold for parallel batches", async () => {
    await Promise.all(Array.from({ length: SOURCE_NEW_GROUPS + 5 }, (_, i) => report("203.0.113.7", [fresh(`p${i}`)])));
    expect(await count("error_groups")).toBe(SOURCE_NEW_GROUPS);
  });

  it("above the daily total each sender may still open one, so a flood cannot hide a real new error", async () => {
    await db.batch(
      Array.from({ length: DAILY_NEW_GROUPS }, (_, i) =>
        db
          .prepare("INSERT INTO error_group_sources (day, source, fingerprint, created) VALUES (?1, ?2, ?3, 1)")
          .bind(TODAY, `s${i % 20}`, `fp${i}`),
      ),
    );
    const res = await report("203.0.113.7", [fresh("real"), fresh("second")]);
    expect(await res.json()).toEqual({ ok: true, accepted: 1, rejected: [{ index: 1, code: "group_limit" }] });
  });

  it("a duplicate batch stays a duplicate", async () => {
    const body = errorBatch();
    const headers = { "cf-connecting-ip": "203.0.113.7" };
    expect((await send(PATH, { body, headers })).status).toBe(202);
    expect(await (await send(PATH, { body, headers })).json()).toEqual({ ok: true, duplicate: true });
  });
});

describe("the sender hash", () => {
  it("is keyed, changes every day, is never the address and is deleted once its day is over", async () => {
    await report("203.0.113.7", [fresh("a")]);
    const tomorrow = { first_t: "2026-10-04T10:00Z", last_t: "2026-10-04T10:00Z" };
    await report("203.0.113.7", [fresh("a", tomorrow)], { fetcher: workerAt(NOW + DAY_MS) });
    const rows = await all<{ day: string; source: string }>("SELECT day, source FROM error_group_sources ORDER BY day");
    expect(rows).toHaveLength(2);
    expect(rows[0]!.source).toMatch(/^[0-9a-f]{32}$/);
    expect(rows[0]!.source).not.toBe(rows[1]!.source);
    expect(JSON.stringify(rows)).not.toContain("203.0.113");

    await runMaintenance(telemetryEnv(makeEnv()), NOW + DAY_MS, { aggregate: false, maxQueries: 20 });
    expect(await all("SELECT DISTINCT day FROM error_group_sources")).toEqual([{ day: "2026-10-04" }]);
  });
});

describe("alert ranking by distinct senders", () => {
  const HOOK = "https://discord.com/api/webhooks/123/test-token";
  const env = telemetryEnv(makeEnv({ ERROR_ALERT_WEBHOOK_URL: HOOK }));

  function recorder() {
    const titles: string[][] = [];
    const bodies: { embeds: { title: string; fields: { name: string; value: string }[] }[] }[] = [];
    const fetcher = (async (_url: string, init: RequestInit) => {
      const body = JSON.parse(String(init.body)) as (typeof bodies)[number];
      bodies.push(body);
      titles.push(body.embeds.map((e) => e.title));
      return new Response(null, { status: 204 });
    }) as unknown as typeof fetch;
    return { titles, bodies, fetcher };
  }

  it("counts a sender once per group and day, however many diagnostic ids it uses", async () => {
    for (let i = 0; i < 4; i++) await report("203.0.113.7", [fresh("a")]);
    await report("198.51.100.9", [fresh("a")]);
    expect(await all("SELECT senders FROM error_groups")).toEqual([{ senders: 2 }]);
  });

  it("a real error seen from two networks beats a full page of invented ones with huge counts", async () => {
    for (let net = 0; net < 3; net++) {
      const fakes = Array.from({ length: SOURCE_NEW_GROUPS }, (_, i) => fresh(`fake${net}_${i}`, { exception_type: "Fake", count: 900 }));
      await report(`192.0.2.${net}`, fakes);
    }
    for (const ip of ["203.0.113.7", "198.51.100.9"]) await report(ip, [fresh("real", { exception_type: "Real" })]);
    const { titles, bodies, fetcher } = recorder();
    await runErrorAlerts(env, fetcher);
    expect(titles[0]).toHaveLength(ALERT_MAX_GROUPS);
    expect(titles[0]![0]).toContain("Real");
    expect(bodies[0]!.embeds[0]!.fields.find((f) => f.name.startsWith("Senders"))!.value).toBe("2");
  });

  it("invented new groups cannot push a growing real group out of the message", async () => {
    for (const ip of ["203.0.113.7", "198.51.100.9"]) await report(ip, [fresh("real", { exception_type: "Real" })]);
    const { titles, fetcher } = recorder();
    await runErrorAlerts(env, fetcher);
    for (let net = 0; net < 3; net++) {
      await report(`192.0.2.${net}`, Array.from({ length: SOURCE_NEW_GROUPS }, (_, i) => fresh(`fake${net}_${i}`, { exception_type: "Fake" })));
    }
    await report("203.0.113.7", [fresh("real", { exception_type: "Real" })]);
    await runErrorAlerts(env, fetcher);
    expect(titles[1]!.some((t) => t.includes("Real"))).toBe(true);
  });

  it("a group waiting since yesterday goes before today's with the same number of senders", async () => {
    await report("203.0.113.7", [fresh("real", { exception_type: "Real" })]);
    const t = { first_t: "2026-10-04T10:00Z", last_t: "2026-10-04T10:00Z" };
    for (let net = 0; net < 2; net++) {
      const fakes = Array.from({ length: SOURCE_NEW_GROUPS }, (_, i) => fresh(`fake${net}_${i}`, { exception_type: "Fake", count: 900, ...t }));
      await report(`192.0.2.${net}`, fakes, { fetcher: workerAt(NOW + DAY_MS) });
    }
    const { titles, fetcher } = recorder();
    await runErrorAlerts(env, fetcher);
    expect(titles[0]![0]).toContain("Real");
  });
});
