/** Support report requests as the desktop app sends them, shared by the support tests. */
import { SUPPORT_BUNDLE_FILES } from "../src/telemetry/zipcheck";

export const HOOK = "https://discord.com/api/webhooks/123/support-token";
export const REPORT_ID = "6f1c2d3e-4a5b-4c6d-8e7f-0123456789ab";

export interface Entry {
  name: string;
  data?: string;
  flags?: number;
  method?: number;
  unpacked?: number;
}

/** A stored (uncompressed) ZIP laid out like Python's zipfile writes it: local headers, central directory, EOCD. */
export function zipOf(entries: Entry[], trailing = 0): Uint8Array {
  const out: number[] = [];
  const u16 = (v: number) => out.push(v & 0xff, (v >>> 8) & 0xff);
  const u32 = (v: number) => out.push(v & 0xff, (v >>> 8) & 0xff, (v >>> 16) & 0xff, (v >>> 24) & 0xff);
  const bytes = (s: string) => out.push(...new TextEncoder().encode(s));
  const offsets: number[] = [];
  for (const e of entries) {
    const data = e.data ?? "{}";
    offsets.push(out.length);
    u32(0x04034b50); u16(20); u16(e.flags ?? 0); u16(e.method ?? 0); u16(0); u16(0); u32(0);
    u32(data.length); u32(e.unpacked ?? data.length); u16(e.name.length); u16(0);
    bytes(e.name); bytes(data);
  }
  const cdOffset = out.length;
  entries.forEach((e, i) => {
    const data = e.data ?? "{}";
    u32(0x02014b50); u16(20); u16(20); u16(e.flags ?? 0); u16(e.method ?? 0); u16(0); u16(0); u32(0);
    u32(data.length); u32(e.unpacked ?? data.length); u16(e.name.length); u16(0); u16(0); u16(0); u16(0); u32(0);
    u32(offsets[i]!);
    bytes(e.name);
  });
  const cdSize = out.length - cdOffset;
  u32(0x06054b50); u16(0); u16(0); u16(entries.length); u16(entries.length); u32(cdSize); u32(cdOffset); u16(0);
  for (let i = 0; i < trailing; i++) out.push(0);
  return new Uint8Array(out);
}

export const APP_FILES: Entry[] = [...SUPPORT_BUNDLE_FILES].map((name) => ({ name }));
export const ZIP = zipOf(APP_FILES);

export async function upload(meta: unknown, bundle: Uint8Array | null = ZIP, headers: Record<string, string> = {}): Promise<Request> {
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

export const meta = (over: Record<string, unknown> = {}) => ({ schema: 1, report_id: REPORT_ID, app_version: "1.1.1", note: "Item Check froze", ...over });

export function recorder(status = 200) {
  const calls: { url: string; form: FormData }[] = [];
  const fetcher = (async (url: string, init: RequestInit) => {
    calls.push({ url, form: init.body as FormData });
    return new Response("{}", { status });
  }) as unknown as typeof fetch;
  return { calls, fetcher };
}
