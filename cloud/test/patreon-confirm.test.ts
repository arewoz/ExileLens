import { beforeEach, describe, expect, it } from "vitest";
import { patreonEnv } from "../src/env";
import { MAX_PENDING_PER_SOURCE } from "../src/patreon/common";
import { runPatreonMaintenance } from "../src/patreon/maintenance";
import { NOW } from "./helpers";
import {
  MockPatreon,
  SHOWS_CODE,
  confirm,
  confirmToken,
  fullLink,
  makePatreonEnv,
  nowS,
  pall,
  pcount,
  pdb,
  pdump,
  poll,
  psend,
  resetPatreonDb,
  returnFromPatreon,
  startLink,
  workerFor,
} from "./patreon-helpers";

let mock: MockPatreon;
let f: ReturnType<typeof workerFor>;

beforeEach(async () => {
  await resetPatreonDb();
  mock = new MockPatreon();
  f = workerFor(NOW, mock);
});

const startFrom = (ip: string, fetcher = f) =>
  psend("/v1/patreon/link/start", { fetcher, body: { schema: 1 }, headers: { "cf-connecting-ip": ip } });
const statusOf = async (s: { session_id: string; poll_token: string }, fetcher = f) =>
  (await (await poll(fetcher, s.session_id, s.poll_token)).json()) as Record<string, unknown>;

describe("pending link sessions per sender", () => {
  it("one network cannot use up the sessions of everybody else", async () => {
    for (let i = 0; i < MAX_PENDING_PER_SOURCE; i++) expect((await startFrom("203.0.113.7")).status).toBe(201);
    const refused = await startFrom("203.0.113.7");
    expect(refused.status).toBe(429);
    expect(refused.headers.get("retry-after")).toBe("60");
    expect(await refused.json()).toEqual({ ok: false, code: "busy" });
    expect((await startFrom("198.51.100.9")).status).toBe(201);
  });

  it("counts an IPv6 /64 as one network and holds for parallel starts", async () => {
    const statuses = (await Promise.all(Array.from({ length: 12 }, (_, i) => startFrom(`2001:db8:1:2::${i + 1}`)))).map((r) => r.status);
    expect(statuses.filter((s) => s === 201)).toHaveLength(MAX_PENDING_PER_SOURCE);
    expect((await startFrom("2001:db8:1:3::1")).status).toBe(201);
  });

  it("a cancelled or expired session frees its place", async () => {
    const first = (await (await startFrom("203.0.113.7")).json()) as { session_id: string; poll_token: string };
    for (let i = 1; i < MAX_PENDING_PER_SOURCE; i++) await startFrom("203.0.113.7");
    expect((await startFrom("203.0.113.7")).status).toBe(429);
    await psend(`/v1/patreon/link/session?session_id=${first.session_id}`, { method: "DELETE", fetcher: f, token: first.poll_token });
    expect((await startFrom("203.0.113.7")).status).toBe(201);
    expect((await startFrom("203.0.113.7", workerFor(NOW + 601_000, mock))).status).toBe(201);
  });

  it("stores a keyed hash, never the address, and forgets it after the session expired", async () => {
    await startFrom("203.0.113.7");
    const rows = await pall<{ source: string }>("SELECT source FROM link_sessions");
    expect(rows[0]!.source).toMatch(/^[0-9a-f]{32}$/);
    expect(await pdump()).not.toContain("203.0.113");
    await runPatreonMaintenance(patreonEnv(makePatreonEnv()), NOW);
    expect(await pall("SELECT source FROM link_sessions")).toEqual(rows);
    await runPatreonMaintenance(patreonEnv(makePatreonEnv()), NOW + 601_000);
    expect(await pall("SELECT source FROM link_sessions")).toEqual([{ source: null }]);
  });
});

describe("confirmation in the browser", () => {
  it("shows the app's code and delivers nothing until Connect is pressed", async () => {
    const s = await startLink(f, undefined, SHOWS_CODE);
    expect(s.user_code).toMatch(/^[A-HJ-NP-Z2-9]{3}-[A-HJ-NP-Z2-9]{3}$/);
    const page = await returnFromPatreon(f, { code: "the-code", state: s.state });
    expect(page.status).toBe(200);
    expect(page.headers.get("cache-control")).toBe("no-store");
    expect(page.headers.get("content-security-policy")).toBe(
      "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'",
    );
    const html = await page.text();
    expect(html).toContain(s.user_code!);
    expect(html).not.toContain("the-code");
    expect(html).not.toContain(s.state);
    expect(html).not.toContain(s.session_id);

    expect(await statusOf(s)).toEqual({ ok: true, status: "pending" });
    expect(await pcount("devices")).toBe(0);

    const done = await confirm(f, confirmToken(html)!);
    expect(done.status).toBe(200);
    expect(await done.text()).toContain("ExileLens is connected");
    expect(await statusOf(s)).toMatchObject({ status: "linked", device_token: expect.any(String) });
    // Once only.
    expect((await confirm(f, confirmToken(html)!)).status).toBe(400);
    expect(await pdump()).not.toContain(confirmToken(html)!);
  });

  it("an app that does not know the code still links; its page asks whether the user started this", async () => {
    const s = await startLink(f);
    expect(s).not.toHaveProperty("user_code");
    const html = await (await returnFromPatreon(f, { code: "c", state: s.state })).text();
    expect(html).toContain("Link Patreon");
    expect(html).not.toMatch(/[A-Z2-9]{3}-[A-Z2-9]{3}/);
    await confirm(f, confirmToken(html)!);
    expect(await statusOf(s)).toMatchObject({ status: "linked", lease: expect.any(Object) });
  });

  it("Cancel gives the app nothing and removes the stored Patreon tokens", async () => {
    const s = await startLink(f, undefined, SHOWS_CODE);
    const html = await (await returnFromPatreon(f, { code: "c", state: s.state })).text();
    expect(await pcount("patreon_links")).toBe(1);
    const page = await confirm(f, confirmToken(html)!, "cancel");
    expect(await page.text()).toContain("Linking was cancelled");
    expect(await statusOf(s)).toEqual({ ok: true, status: "denied" });
    expect(await pcount("patreon_links")).toBe(0);
    expect((await confirm(f, confirmToken(html)!)).status).toBe(400);
    expect(await statusOf(s)).toEqual({ ok: true, status: "denied" });
  });

  it("Cancel keeps a link that another PC of the same person uses", async () => {
    await fullLink(f);
    const s = await startLink(f);
    const html = await (await returnFromPatreon(f, { code: "c2", state: s.state })).text();
    await confirm(f, confirmToken(html)!, "cancel");
    expect(await pcount("patreon_links")).toBe(1);
    expect(await pcount("devices")).toBe(1);
  });

  it("whoever started the session cannot confirm it: the link and its state give no token", async () => {
    const s = await startLink(f);
    await returnFromPatreon(f, { code: "c", state: s.state }); // the victim's browser holds the page
    const replay = await returnFromPatreon(f, { code: "x", state: s.state });
    expect(replay.status).toBe(400);
    expect(confirmToken(await replay.text())).toBeNull();
    for (const guess of [s.state, s.poll_token, "A".repeat(43), "short", ""]) expect((await confirm(f, guess)).status).toBe(400);
    expect(await statusOf(s)).toEqual({ ok: true, status: "pending" });
    expect(await pcount("devices")).toBe(0);
  });

  it("an unconfirmed session expires, can be cancelled from the app, and needs a real form post", async () => {
    const s = await startLink(f);
    const token = confirmToken(await (await returnFromPatreon(f, { code: "c", state: s.state })).text())!;
    const late = workerFor(NOW + 601_000, mock);
    expect((await confirm(late, token)).status).toBe(400);
    expect(await statusOf(s, late)).toEqual({ ok: true, status: "expired" });

    const s2 = await startLink(f);
    const token2 = confirmToken(await (await returnFromPatreon(f, { code: "c", state: s2.state })).text())!;
    await psend(`/v1/patreon/link/session?session_id=${s2.session_id}`, { method: "DELETE", fetcher: f, token: s2.poll_token });
    expect((await confirm(f, token2)).status).toBe(400);
    expect(await statusOf(s2)).toEqual({ ok: true, status: "cancelled" });

    expect((await psend("/v1/patreon/oauth/confirm", { fetcher: f, method: "GET" })).status).toBe(405);
    expect((await psend("/v1/patreon/oauth/confirm", { fetcher: f, body: { token: token2 } })).status).toBe(400);
    const off = await confirm(f, token2, "connect", makePatreonEnv({ PATREON_LINK_ENABLED: "false" }));
    expect(off.status).toBe(503);
    expect(off.headers.get("content-type")).toMatch(/^text\/html/);
  });

  it("maintenance keeps the link of a session that is waiting for the button", async () => {
    const s = await startLink(f);
    await returnFromPatreon(f, { code: "c", state: s.state });
    await pdb.prepare("UPDATE patreon_links SET created_at = ?1").bind(nowS - 30 * 86_400).run(); // an old link, linked again
    await runPatreonMaintenance(patreonEnv(makePatreonEnv()), NOW + 60_000);
    expect(await pcount("patreon_links")).toBe(1);
    await runPatreonMaintenance(patreonEnv(makePatreonEnv()), NOW + 2 * 3_600_000);
    expect(await pcount("patreon_links")).toBe(0);
  });
});
