/**
 * Stops a deployment whose D1 databases are not both real: `TARGET_ENV=staging node scripts/check-database-ids.mjs`.
 *
 * The manual deploy workflow runs this from cloud/ before it installs or migrates anything, so it uses only Node
 * itself. It reads every [[env.<TARGET_ENV>.d1_databases]] block of wrangler.toml; the top-level blocks (local
 * development) keep their placeholder ids.
 */
import { readFileSync } from "node:fs";

const REQUIRED = ["TELEMETRY_DB", "PATREON_DB"];
const UUID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
const PLACEHOLDER = /^0{8}-/;

const target = process.env.TARGET_ENV ?? "";
const header = `[[env.${target}.d1_databases]]`;

const ids = new Map();
let block = null;
for (const raw of readFileSync("wrangler.toml", "utf8").split(/\r?\n/)) {
  const line = raw.trim();
  if (line.startsWith("[")) {
    block = line.startsWith(header) ? {} : null;
    continue;
  }
  const setting = /^(binding|database_id)\s*=\s*"([^"]*)"/.exec(line);
  if (!block || !setting) continue;
  block[setting[1]] = setting[2];
  if (block.binding) ids.set(block.binding, block.database_id ?? "");
}

const bad = REQUIRED.filter((name) => !UUID.test(ids.get(name) ?? "") || PLACEHOLDER.test(ids.get(name)));
if (bad.length > 0) {
  console.error(`No real database_id for ${bad.join(" and ")} in ${header} of wrangler.toml; nothing was deployed.`);
  process.exit(1);
}
console.log(`Real database ids for ${REQUIRED.join(" and ")} (${target}).`);
