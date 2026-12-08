/**
 * Structural check of a support-package ZIP, without decompressing anything.
 *
 * The desktop app (src/exilelens/diagnostics/bundle.py) writes exactly these files. The Worker reads the ZIP's
 * central directory and refuses anything else: unknown or duplicate names, encryption, methods other than
 * stored/deflate, ZIP64, multi-disk archives, data before or after the archive, or a declared uncompressed size far
 * beyond what the app can produce. This keeps the channel from becoming a free file drop.
 */

/** File names the desktop app packs into a support package. */
export const SUPPORT_BUNDLE_FILES: ReadonlySet<string> = new Set([
  "manifest.json",
  "summary.json",
  "events.json",
  "reproduction.txt",
  "application.log.tail.txt",
]);

/** The app's largest part is a 256 KiB log tail plus 400 events; 16 MiB unpacked leaves a wide margin. */
export const SUPPORT_MAX_UNCOMPRESSED_BYTES = 16 * 1024 * 1024;

const EOCD_SIZE = 22;
const CDH_SIZE = 46;
const MAX_COMMENT = 0xffff;

function u16(b: Uint8Array, at: number): number {
  return b[at]! | (b[at + 1]! << 8);
}

function u32(b: Uint8Array, at: number): number {
  return (b[at]! | (b[at + 1]! << 8) | (b[at + 2]! << 16) | (b[at + 3]! << 24)) >>> 0;
}

function sig(b: Uint8Array, at: number, third: number, fourth: number): boolean {
  return b[at] === 0x50 && b[at + 1] === 0x4b && b[at + 2] === third && b[at + 3] === fourth;
}

function findEocd(b: Uint8Array): number {
  const last = b.length - EOCD_SIZE;
  const first = Math.max(0, last - MAX_COMMENT);
  for (let at = last; at >= first; at--) {
    if (sig(b, at, 0x05, 0x06) && at + EOCD_SIZE + u16(b, at + 20) === b.length) return at;
  }
  return -1;
}

/** Null when the bytes are a support package the app could have written, else a short reason (for tests/logs). */
export function supportBundleProblem(b: Uint8Array): string | null {
  if (b.length < EOCD_SIZE + CDH_SIZE || !sig(b, 0, 0x03, 0x04)) return "not_zip";
  const eocd = findEocd(b);
  if (eocd < 0) return "no_directory";
  const entries = u16(b, eocd + 10);
  const cdSize = u32(b, eocd + 12);
  const cdOffset = u32(b, eocd + 16);
  if (u16(b, eocd + 4) !== 0 || u16(b, eocd + 6) !== 0 || u16(b, eocd + 8) !== entries) return "multi_disk";
  if (entries === 0 || entries > SUPPORT_BUNDLE_FILES.size) return "entry_count";
  if (cdOffset + cdSize !== eocd) return "directory_bounds";

  const seen = new Set<string>();
  let unpacked = 0;
  let at = cdOffset;
  for (let i = 0; i < entries; i++) {
    if (at + CDH_SIZE > eocd || !sig(b, at, 0x01, 0x02)) return "directory_entry";
    const flags = u16(b, at + 8);
    const method = u16(b, at + 10);
    const size = u32(b, at + 24);
    const nameLen = u16(b, at + 28);
    const next = at + CDH_SIZE + nameLen + u16(b, at + 30) + u16(b, at + 32);
    const local = u32(b, at + 42);
    if (next > eocd) return "directory_entry";
    if (flags & 0x0001) return "encrypted";
    if (method !== 0 && method !== 8) return "method";
    let name = "";
    for (let j = at + CDH_SIZE; j < at + CDH_SIZE + nameLen; j++) name += String.fromCharCode(b[j]!);
    if (!SUPPORT_BUNDLE_FILES.has(name)) return "unexpected_file";
    if (seen.has(name)) return "duplicate_file";
    seen.add(name);
    if (local >= cdOffset || !sig(b, local, 0x03, 0x04)) return "local_header";
    unpacked += size;
    if (unpacked > SUPPORT_MAX_UNCOMPRESSED_BYTES) return "too_large_unpacked";
    at = next;
  }
  if (at !== eocd) return "directory_bounds";
  if (!seen.has("manifest.json")) return "no_manifest";
  return null;
}
