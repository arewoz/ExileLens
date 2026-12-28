# Third-party components

## Path of Building 2 (external engine)

| Field | Value |
|---|---|
| Source | https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2 |
| License | MIT (see `LICENSE.md` in engine checkout) |
| Usage | Normal installed distribution or developer checkout invoked headlessly |
| Tested revision | `60e8e7c4b761f12421c6b883e17cf6fa7a94ab65` |

PoB ships `lua51.dll` (PUC-Rio Lua / LuaJIT-compatible runtime). This product loads that DLL, PoB's Lua modules and assets from the configured installation at runtime. The PoB application and runtime are not copied into ExileLens. Loot Filters bundles derived offline item-base, affix-pool and skill-fact JSON snapshots from the MIT-licensed revision listed above; the same upstream copyright and permission notice is shipped in `THIRD_PARTY_NOTICES.txt`.

The native ground-base registry also records factual BaseType/class/acquisition evidence from [PoE2DB](https://poe2db.tw/us/), retrieved 2026-10-12. It includes source and evidence status in the accompanying JSON, without copied branding, filter artwork, descriptive pages or external styling assets. These facts are evidence for static validation; native client acceptance remains separate.

The filter preview ground image is original artwork generated for ExileLens using the built-in image generation tool. It contains no game screenshot, external filter artwork or branding. Visual V4 styling and preview geometry are implemented by ExileLens.

PoB's installer intentionally excludes `src/HeadlessWrapper.lua` and `src/_SimpleGraphic.def.lua`. ExileLens therefore ships an adapted headless bootstrap and a vendored copy of the SimpleGraphic headless API definitions from the tested upstream revision. PoB is MIT-licensed, permitting use, modification, and redistribution provided the copyright and permission notice is included. The release package includes that notice in `THIRD_PARTY_NOTICES.txt`.

## Archived local tooling

Stormweaver optimization scripts under `pob2-local-artifacts/tooling-archive/tools/` are local research artifacts. Phase 1 **adapted concepts** from `run.py`, `lab.lua`, and `mut.lua` into new files in this repository (`src/exilelens/pob/lua_host.py`, `runtime/lua/bridge.lua`). No bulk copy of the archive.

## External references consulted (secondary)

- PathOfBuildingCommunity/PathOfBuilding-PoE2 headless wrapper pattern
- Community MCP-style PoB2 wrappers (architecture validation only; not used as primary implementation)

No third-party code was vendored into this repository in Phase 1. Installed-PoB support subsequently added only the two small headless support files described above; it does not redistribute the PoB application, runtime DLLs, modules, data, or assets.

## Optional online services (R2)

ExileLens can talk to the following external services. None is required for any ExileLens feature.

| Service | Used for | When | Notes |
|---|---|---|---|
| GitHub (api.github.com, github.com) | Release list, signed update manifest, update package | Packaged builds, about every 24 h (6 h for linked supporters); package only on user action or supporter automation | Update authority; every package is verified against the signed manifest |
| Cloudflare Workers + D1 | The optional ExileLens cloud service in `cloud/` (usage statistics, error reports, Patreon link/lease) | Only if the build has a configured endpoint and you opted in / linked | Free plan; source in this repository; no third-party code is bundled |
| Patreon (patreon.com, API v2) | Optional supporter linking, performed by the ExileLens service in your browser; the app never receives Patreon tokens or profile data | Only when you click Link Patreon | Uses Patreon's official OAuth with the `identity` scope; subject to Patreon's terms |

The app carries one public certificate, ISRG Root X1 (Let's Encrypt), so that it can verify these servers when Windows has not added
that root to its store yet (`src/exilelens/tls.py`).

Python/Node dependencies of the cloud Worker are development-time only (`cloud/package.json`); the Worker bundle contains no third-party runtime code beyond the Cloudflare Workers platform.
