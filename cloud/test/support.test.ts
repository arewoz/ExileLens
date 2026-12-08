import { beforeEach, describe, expect, it } from "vitest";
import { telemetryEnv, type Env } from "../src/env";
import { SUPPORT_DAILY_CAP, SUPPORT_MAX_BUNDLE_BYTES, handleSupportReport } from "../src/telemetry/support";
import { NOW, all, db, makeEnv, send } from "./helpers";

const HOOK = "https://discord.com/api/webhooks/123/support-token";
const REPORT_ID = "6f1c2d3e-4a5b-4c6d-8e7f-0123456789ab";
const ZIP = new Uint8Array([0x50, 0x4b, 0x03, 0x04, 1, 2, 3, 4]);

beforeEach(async () => {
  await db.prepare("DELETE FROM support_reports").run();
});

const env = (over: Partial<Env> = { SUPPORT_WEBHOOK_URL: HOOK }) => telemetryEnv(makeEnv(over));

async function upload(meta: unknown, bundle: Uint8Array | null = ZIP, headers: Record<string, string> = {}): Promise<Request> {
  const form = new FormData();
  form.append("meta", typeof meta === "string" ? meta : JSON.stringify(meta));
  if (bundle) form.append("bundle", new Blob([bundle], { type: "application/zip" }), "bundle.zip");
  const probe = new Request("https://api.test/v1/support/report", { method: "POST", body: form });
  const body = new Uint8Array(await probe.arrayBuffer());
  return new Request("https://api.test/v1/support/report", {
    method: "POST",
    body,
    headers: { "content-type": probe.headers.get("content-type")!, "content-length": String(body.byteLength), ...headers },
  });
}

const meta = (over: Record<string, unknown> = {}) => ({ schema: 1, report_id: REPORT_ID, app_version: "1.1.1", note: "Item Check froze", ...over });

function recorder(status = 200) {
  const calls: { url: string; form: FormData }[] = [];
  const fetcher = (async (url: string, init: RequestInit) => {
    calls.push({ url, form: init.body as FormData });
    return new Response("{}", { status });
  }) as unknown as typeof fetch;
  return { calls, fetcher };
}

describe("support reports", () => {
  it("forward the ZIP to Discord as an attachment and keep only the report id and day", async () => {
    const { calls, fetcher } = recorder();
    const res = await handleSupportReport(env(), await upload(meta()), NOW, fetcher);
    expect(res.status).toBe(202);
    expect(await res.json()).toEqual({ ok: true, reference: "6f1c2d3e" });
    expect(calls).toHaveLength(1);
    expect(calls[0]!.url).toBe(HOOK);
    const payload = JSON.parse(String(calls[0]!.form.get("payload_json")));
    expect(payload.allowed_mentions).toEqual({ parse: [] });
    expect(payload.content).toContain("Support report 6f1c2d3e from ExileLens 1.1.1");
    expect(payload.content).toContain("Item Check froze");
    const file = calls[0]!.form.get("files[0]") as File;
    expect(file.name).toBe("exilelens-report-6f1c2d3e.zip");
    expect(new Uint8Array(await file.arrayBuffer())).toEqual(ZIP);
    expect(await all("SELECT * FROM support_reports")).toEqual([{ report_id: REPORT_ID, day: "2026-10-03" }]);
  });

  it("answer a retried upload once, without a second Discord message", async () => {
    const { calls, fetcher } = recorder();
    await handleSupportReport(env(), await upload(meta()), NOW, fetcher);
    const again = await handleSupportReport(env(), await upload(meta()), NOW, fetcher);
    expect(again.status).toBe(200);
    expect(await again.json()).toMatchObject({ duplicate: true, reference: "6f1c2d3e" });
    expect(calls).toHaveLength(1);
  });

  it("release the slot when Discord refuses, so the user can retry", async () => {
    const { fetcher } = recorder(500);
    const res = await handleSupportReport(env(), await upload(meta()), NOW, fetcher);
    expect(res.status).toBe(502);
    expect(await all("SELECT * FROM support_reports")).toEqual([]);
  });

  it("stay off without a Discord webhook or behind the kill switch, and fall back to the alert webhook", async () => {
    const { calls, fetcher } = recorder();
    expect((await handleSupportReport(env({}), await upload(meta()), NOW, fetcher)).status).toBe(503);
    expect((await handleSupportReport(env({ SUPPORT_WEBHOOK_URL: "https://example.com/x" }), await upload(meta()), NOW, fetcher)).status).toBe(503);
    expect((await handleSupportReport(env({ SUPPORT_WEBHOOK_URL: HOOK, SUPPORT_REPORTS_ENABLED: "false" }), await upload(meta()), NOW, fetcher)).status).toBe(503);
    expect(calls).toEqual([]);
    expect((await handleSupportReport(env({ ERROR_ALERT_WEBHOOK_URL: HOOK }), await upload(meta()), NOW, fetcher)).status).toBe(202);
  });

  it("reject anything that is not a small ZIP with a valid meta", async () => {
    const { calls, fetcher } = recorder();
    const status = async (req: Request | Promise<Request>) => (await handleSupportReport(env(), await req, NOW, fetcher)).status;
    expect(await status(await upload(meta({ report_id: "not-a-uuid" })))).toBe(400);
    expect(await status(await upload(meta({ app_version: "1.1.1; drop" })))).toBe(400);
    expect(await status(await upload(meta({ note: "x".repeat(501) })))).toBe(400);
    expect(await status(await upload(meta({ extra: 1 })))).toBe(400);
    expect(await status(await upload("{not json"))).toBe(400);
    expect(await status(await upload(meta(), null))).toBe(400);
    expect(await status(await upload(meta(), new Uint8Array([1, 2, 3, 4, 5])))).toBe(400);
    expect(await status(await upload(meta(), new Uint8Array(SUPPORT_MAX_BUNDLE_BYTES + 1).fill(0x50)))).toBe(413);
    expect(await status(await upload(meta(), ZIP, { "content-length": String(64 * 1024 * 1024) }))).toBe(413);
    const json = new Request("https://api.test/v1/support/report", { method: "POST", body: "{}", headers: { "content-type": "application/json" } });
    expect(await status(json)).toBe(415);
    expect(calls).toEqual([]);
  });

  it("stop at the daily cap and drop ids older than a week", async () => {
    const stale = db.prepare("INSERT INTO support_reports (report_id, day) VALUES (?1, '2026-09-01')").bind("old");
    const today = Array.from({ length: SUPPORT_DAILY_CAP }, (_, i) =>
      db.prepare("INSERT INTO support_reports (report_id, day) VALUES (?1, '2026-10-03')").bind(`id-${i}`),
    );
    await db.batch([stale, ...today]);
    const { calls, fetcher } = recorder();
    const res = await handleSupportReport(env(), await upload(meta()), NOW, fetcher);
    expect(res.status).toBe(429);
    expect(calls).toEqual([]);
    await db.prepare("DELETE FROM support_reports WHERE report_id = 'id-0'").run();
    expect((await handleSupportReport(env(), await upload(meta()), NOW, fetcher)).status).toBe(202);
    expect(await all("SELECT * FROM support_reports WHERE report_id = 'old'")).toEqual([]);
  });

  it("is routed at POST /v1/support/report and refuses other methods", async () => {
    expect((await send("/v1/support/report", { method: "GET" })).status).toBe(405);
    // No webhook in the default test env: the route exists and stays off.
    expect((await send("/v1/support/report", { body: {} })).status).toBe(503);
  });
});
