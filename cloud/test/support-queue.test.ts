import { beforeEach, describe, expect, it } from "vitest";
import { telemetryEnv, type Env } from "../src/env";
import { runScheduled } from "../src/telemetry/maintenance";
import {
  SUPPORT_DAILY_CAP,
  SUPPORT_QUEUE_MAX,
  SUPPORT_QUEUE_PER_RUN,
  SUPPORT_SOURCE_DAILY_CAP,
  deliverQueuedReports,
  handleSupportReport,
} from "../src/telemetry/support";
import { NOW, TODAY, all, db, makeEnv } from "./helpers";
import { HOOK, ZIP, meta, recorder, upload } from "./support-helpers";

const DAY_MS = 86_400_000;
const env = (over: Partial<Env> = {}) => telemetryEnv(makeEnv({ SUPPORT_WEBHOOK_URL: HOOK, ...over }));
const id = (i: number) => `6f1c2d3e-4a5b-4c6d-8e7f-${String(i).padStart(12, "0")}`;
/** What an app that tells its user about the queue sends. Released apps do not send the header. */
const QUEUE = { "x-exilelens-support-queue": "1" };

beforeEach(async () => {
  await db.batch([db.prepare("DELETE FROM support_reports"), db.prepare("DELETE FROM support_queue")]);
});

async function fillDay(): Promise<void> {
  await db.batch(
    Array.from({ length: SUPPORT_DAILY_CAP }, (_, i) =>
      db.prepare("INSERT INTO support_reports (report_id, day) VALUES (?1, ?2)").bind(`full-${i}`, TODAY),
    ),
  );
}

describe("support reports above the daily total", () => {
  it("wait in the queue and reach Discord unchanged on a later run, then nothing of the file is left", async () => {
    await fillDay();
    const { calls, fetcher } = recorder();
    const res = await handleSupportReport(env(), await upload(meta({ report_id: id(1) }), ZIP, QUEUE), NOW, fetcher);
    expect(res.status).toBe(202);
    expect(await res.json()).toEqual({ ok: true, reference: "6f1c2d3e", queued: true });
    expect(calls).toEqual([]);

    expect(await deliverQueuedReports(env(), fetcher)).toBe(1);
    expect(calls).toHaveLength(1);
    const payload = JSON.parse(String(calls[0]!.form.get("payload_json")));
    expect(payload.content).toContain("Support report 6f1c2d3e from ExileLens 1.1.1");
    expect(payload.content).toContain("Item Check froze");
    const file = calls[0]!.form.get("files[0]") as File;
    expect(new Uint8Array(await file.arrayBuffer())).toEqual(ZIP);
    expect(await all("SELECT * FROM support_queue")).toEqual([]);
    expect(await deliverQueuedReports(env(), fetcher)).toBe(0);
    expect(calls).toHaveLength(1);

    // A retried upload is still answered once.
    const again = await handleSupportReport(env(), await upload(meta({ report_id: id(1) }), ZIP, QUEUE), NOW, fetcher);
    expect(await again.json()).toMatchObject({ duplicate: true });
  });

  it("are refused as before for an app that never told its user the file may wait", async () => {
    await fillDay();
    const { calls, fetcher } = recorder();
    const res = await handleSupportReport(env(), await upload(meta()), NOW, fetcher);
    expect(res.status).toBe(429);
    expect(await res.json()).toMatchObject({ code: "daily_cap" });
    expect(Number(res.headers.get("retry-after"))).toBeGreaterThan(0);
    expect(await all("SELECT * FROM support_queue")).toEqual([]);
    expect(calls).toEqual([]);
  });

  it("stop when the queue is full", async () => {
    await fillDay();
    await db.batch(
      Array.from({ length: SUPPORT_QUEUE_MAX }, (_, i) =>
        db.prepare("INSERT INTO support_reports (report_id, day, queued) VALUES (?1, ?2, 1)").bind(`waiting-${i}`, TODAY),
      ),
    );
    const { fetcher } = recorder();
    const res = await handleSupportReport(env(), await upload(meta(), ZIP, QUEUE), NOW, fetcher);
    expect(res.status).toBe(429);
    expect(await res.json()).toMatchObject({ code: "daily_cap" });
  });

  it("leave the queue a few per run; a report Discord refuses goes behind the others", async () => {
    await fillDay();
    const { fetcher } = recorder();
    for (let i = 0; i < SUPPORT_QUEUE_PER_RUN + 1; i++) {
      await handleSupportReport(env(), await upload(meta({ report_id: id(i) }), ZIP, QUEUE), NOW + i, fetcher);
    }
    const down = recorder(500);
    expect(await deliverQueuedReports(env(), down.fetcher)).toBe(0);
    expect(down.calls).toHaveLength(SUPPORT_QUEUE_PER_RUN);
    expect(await all("SELECT report_id FROM support_queue")).toHaveLength(SUPPORT_QUEUE_PER_RUN + 1);
    const up = recorder();
    expect(await deliverQueuedReports(env(), up.fetcher)).toBe(SUPPORT_QUEUE_PER_RUN);
    expect(await all("SELECT report_id FROM support_queue")).toHaveLength(1);
    expect(await all("SELECT 1 FROM support_queue WHERE report_id = ?1", id(SUPPORT_QUEUE_PER_RUN))).toEqual([]);
  });

  it("respect the kill switch while waiting", async () => {
    await fillDay();
    const { calls, fetcher } = recorder();
    await handleSupportReport(env(), await upload(meta(), ZIP, QUEUE), NOW, fetcher);
    expect(await deliverQueuedReports(env({ SUPPORT_REPORTS_ENABLED: "false" }), fetcher)).toBe(0);
    expect(calls).toEqual([]);
    expect(await all("SELECT report_id FROM support_queue")).toHaveLength(1);
  });
});

describe("support report limits", () => {
  it("hold for parallel uploads from one sender", async () => {
    const { calls, fetcher } = recorder();
    const requests = await Promise.all(
      Array.from({ length: SUPPORT_SOURCE_DAILY_CAP + 4 }, (_, i) =>
        upload(meta({ report_id: id(i) }), ZIP, { "cf-connecting-ip": "203.0.113.7" }),
      ),
    );
    const statuses = (await Promise.all(requests.map((r) => handleSupportReport(env(), r, NOW, fetcher)))).map((r) => r.status);
    expect(statuses.filter((s) => s === 202)).toHaveLength(SUPPORT_SOURCE_DAILY_CAP);
    expect(calls).toHaveLength(SUPPORT_SOURCE_DAILY_CAP);
  });

  it("treat one IPv6 /64 as one sender", async () => {
    const { fetcher } = recorder();
    const from = async (ip: string, i: number) =>
      (await handleSupportReport(env(), await upload(meta({ report_id: id(i) }), ZIP, { "cf-connecting-ip": ip }), NOW, fetcher)).status;
    for (let i = 0; i < SUPPORT_SOURCE_DAILY_CAP; i++) expect(await from(`2001:db8:1:2::${i + 1}`, i)).toBe(202);
    expect(await from("2001:db8:1:2:ffff::1", 50)).toBe(429);
    expect(await from("2001:db8:1:3::1", 51)).toBe(202);
  });
});

describe("scheduled support clean-up", () => {
  it("drops sender hashes of past days and reports and files older than a week without waiting for a new report", async () => {
    await db.batch([
      db.prepare("INSERT INTO support_reports (report_id, day, source) VALUES ('yesterday', '2026-10-02', 'abc')"),
      db.prepare("INSERT INTO support_reports (report_id, day, queued) VALUES ('old', '2026-09-20', 1)"),
      db.prepare("INSERT INTO support_queue (report_id, day, app_version, bundle) VALUES ('old', '2026-09-20', '1.1.1', 'UEs=')"),
    ]);
    await runScheduled(telemetryEnv(makeEnv()), NOW); // no webhook configured: clean-up still runs
    expect(await all("SELECT report_id, source FROM support_reports")).toEqual([{ report_id: "yesterday", source: null }]);
    expect(await all("SELECT * FROM support_queue")).toEqual([]);
    await runScheduled(telemetryEnv(makeEnv()), NOW + DAY_MS);
  });
});
