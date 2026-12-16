# geoetl Roadmap

Working plan for geoetl's development, phased so each step is safe to
build on top of rather than racing ahead on untested ground. Check items
off as they land; add new ones as they come up.

## Current priority — more working sources before the review deadline

Pulled forward ahead of Phase 1's remaining items and Phase 2 (paused,
not abandoned — see its expanded plan below) because of a hard deadline:
a few weeks to have enough sources working for this year's review.
Target: Sentinel-2, Landsat, Planet Basemaps, and NAIP if feasible in the
time available. Addability checked against the *live* MPC STAC API
(https://planetarycomputer.microsoft.com/api/stac/v1), not assumed from
reading the code -- see the "Not GEE" line below in Phase 3, which turned
out to be too optimistic about NAIP for exactly this reason.

**Done** — all four target sources are implemented, live-verified, and
documented: each has a `docs/examples.md` walkthrough (AOI construction,
config, run, output verification) alongside the implementation and
test-suite work logged below. Next up: the remaining Phase 1 items,
then Phase 2.

- [x] **Sentinel-2** (`mpc_sentinel2`) — **confirmed working end-to-end**
      against live data (Phoenix, AZ AOI, June 2023): 40 items found,
      composite built, chip clipped correctly (3 bands, uint16, 98%
      non-zero, sane reflectance range). Along the way, fixed a real bug
      in `MPCSource.find_local_tiles`: it compared cached-composite
      bounds (UTM metres) directly against the AOI geometry (WGS84
      degrees) with no reprojection, so the cache lookup silently never
      hit. Added a regression test with a tile in a different CRS (the
      existing test's fixture happened to use WGS84 for both sides,
      masking the bug).
- [x] **Landsat** (`mpc_landsat8`/`mpc_landsat5`) — **confirmed working
      end-to-end** against live data, same AOI/month: 4 items found,
      composite built, chip clipped correctly (6 bands, uint16, 97%
      non-zero). Covered by the same `find_local_tiles` fix above.
- [x] **Planet Basemaps** (`planet`) — **confirmed working end-to-end**
      against the real Planet API with a live key, after fixing two real
      bugs this surfaced: (1) `download_tiles_for_geometry` fetched quad
      download links with `urllib.request.urlretrieve`, which sends no
      auth header — confirmed live that those links need the same Basic
      auth as the rest of the API, so every quad download was silently
      failing; switched to the already-authenticated `requests.Session`.
      (2) `ImagerySource.has_all_tiles`/`scan_local_tiles` (shared by
      every source) had the same CRS-comparison bug as Sentinel-2/Landsat
      above — Planet quads are Web Mercator, geom is WGS84 — so
      `find_local_tiles` never found an already-downloaded quad. Fixed in
      the base class, so MPC's `has_all_tiles` resumability check (used
      by `pipeline.py`) benefits too. Verified: downloaded a real quad
      from `global_monthly_2023_06_mosaic`, cache-hit via
      `find_local_tiles`, clipped a valid 4-band uint8 chip.
- [x] **NAIP** — standalone `NAIPSource(ImagerySource)` in
      `geoetl/io/naip.py` (new sensor string `mpc_naip`), deliberately not
      a subclass of `MPCSource`: NAIP items expose a single multi-band
      `image` asset (4-band RGBIR COG) with no `eo:cloud_cover`/mask band,
      so there's no masking or per-pixel time-median to share — it mirrors
      `MPCSource`'s cached-composite *contract* instead
      (`find_local_tiles`/`download_tiles_for_geometry`/
      `clip_to_geometry`, same `AOITooLargeError` safety cap, lower
      default `max_composite_mb` given NAIP's much finer resolution).
      Multi-year handling: a realistic date window spans several
      acquisition cycles at different native resolutions/UTM zones at the
      same spot (confirmed live: 1.0m in 2015/2017, 0.6m in 2019/2021,
      0.3m in 2023) — `_select_flight` picks the single most recent
      flight (by `naip:year`) and merges only its tiles, never blending
      years/resolutions; an explicit `catalog.naip_year` pins a specific
      flight for reproducibility. Output: uint8, 4 bands (R/G/B/NIR),
      passthrough DN, native resolution, no masking/scaling.
      Found and fixed live: `pystac_client` migrates newer NAIP items'
      `proj:epsg` (int) property to `proj:code` (e.g. `"EPSG:26912"`) and
      drops the old key entirely — MPC's raw JSON (and older items) still
      use `proj:epsg`, so a real search over a wide date window returned a
      mix of both. `_item_crs` now checks both property names. Verified
      live against Phoenix, AZ: searched 2010–2023, correctly picked 4
      tiles from the 2023 flight, built and cached a composite, cache-hit
      via `find_local_tiles`, clipped a valid 4-band uint8 chip (97.9%
      non-zero). Docs: added a NAIP tab to `docs/examples.md` (point-based
      AOI, buffered far smaller than Planet's given NAIP's much finer
      resolution; covers the latest-flight-wins window, the
      `catalog.naip_year` pin, and the `png_scale_divisor` caveat for
      `uint8` output).

## Phase 1 — Foundations (unlocks everything else safely)

Building providers/formats on a zero-test codebase means every addition
after this point is untested. This phase makes the rest of the plan safe
to execute quickly.

- [x] **Test suite + CI** — unit tests for the pure logic (band config,
      PNG scaling math, size-cap triggering, path construction, env-var
      expansion), a conformance test for the `ImagerySource` interface so
      a new provider can't silently violate it, integration tests against
      mocked STAC/API responses (not live MPC/Planet calls in CI).
      GitHub Actions wired to run on every PR. 112 tests, 84% coverage.
      Still open: MPC's actual cloud-masking/compositing math is
      untested — see `TESTING_PLAN.md`.
- [x] **Config validation** — `geoetl/config.py`'s `validate_config()`,
      run once up front by `run_pipeline()` before any AOI is touched.
      Catches the misconfigurations that previously either failed deep
      in the stack with a cryptic `KeyError`, silently fell back to a
      default instead of erroring (e.g. `output.format: "PNG"` wrong
      case), or didn't raise at all (`output.sub_root` without
      `sub_root_column` failing every AOI silently). 100% test coverage.
- [ ] **Remaining docs pages** — Configuration Reference, How-to guides,
      Extending, Troubleshooting, Contributing (from the original
      outline). JOSS explicitly checks for statement-of-need / install /
      example-usage / API-docs / community-guidelines, and these need to
      exist before submission regardless.
- [ ] **PyPI packaging + tagged releases** — needed for "installable via
      a standard package manager" and for the eventual Zenodo
      archival/DOI step.

## Phase 2 — Architecture upgrades everything else builds on

**Paused** (not abandoned) in favor of the sources push above, given the
review deadline. Picking back up once that's done.

- [ ] **STAC-aware output** (#4) — the "Load" completion already scoped.
      Worth sequencing before temporal stacking and coordinate formats
      because it actually subsumes #8: a STAC Item always carries both
      full geometry and bbox as standard fields, so "different spatial
      output formats" is mostly solved for free once chips are STAC Items
      instead of flat JSON sidecars. Detailed plan, to revisit before
      starting:
      1. Add `pystac` as an explicit direct dependency (already pulled in
         transitively via `pystac-client`/`odc-stac`, but we'd be
         constructing STAC objects directly now, not just consuming them).
      2. New module `geoetl/stac.py`: builds one `pystac.Item` per AOI per
         time-step (matches today's one-chip-per-timestep layout) and a
         `pystac.Collection` per `dataset_name`, under a root
         `pystac.Catalog`.
      3. Geometry fidelity: today `coords.json` only stores the AOI's
         *centroid* (`pipeline.py`'s `row.geometry.centroid.x/y`). STAC
         Items need the real AOI geometry + bbox, so `row.geometry` has
         to be threaded through to wherever the Item gets built.
      4. Item content: geometry/bbox = the real AOI geometry; properties =
         `label`, `aoi_id`, `datetime` (or `start_datetime`/
         `end_datetime` for a composite window), sensor name, band list,
         cloud_cover_max, composite method, plus the `proj:epsg`
         extension for CRS; assets = the chip file itself, correct media
         type, `role: data`.
      5. **Open decision — checkpointing/write strategy**: `catalog.
         normalize_and_save()` re-serializes the whole tree every call —
         fine at today's `checkpoint_every` cadence for small runs,
         possibly slow at "AOI sets spanning a full state or country"
         scale. Alternative: append each Item as one line to a plain
         NDJSON file during the run, finalize into a real `pystac.
         Catalog` at the end. Decide before implementing.
      6. Resumability: a chip already on disk from an interrupted run must
         still get reconciled into the catalog on resume if the catalog
         write itself didn't make it to disk before the crash.
      7. **Open decision — backward compatibility**: keep the existing
         `_ys.json`/`_coords.json`/`aoi_mapping.json` sidecars always-on
         alongside STAC output, make STAC opt-in via a new `output.stac:
         true` flag, or replace the sidecars outright? Leaning opt-in
         flag first, but changes the config surface, so decide together.
      8. Extend `geoetl/config.py` for whatever new `output.stac*` keys
         land.
      9. Tests: Item/Collection shape correctness, the resumability case
         above, a round-trip check (`pystac.Catalog` reads back what we
         wrote, `.validate()` passes).
      10. Docs: a new "STAC output" how-to page; update
          `docs/concepts.md`'s Load-stage diagram and Output-formats
          section.
      11. Proof-of-interop example, rescoped after checking: TorchGeo has
          no merged, built-in STAC loader as of this writing (PR #3670
          proposes one reading a STAC-GeoParquet index, not a live
          catalog — still open). Realistic version: a short script
          showing `pystac` reading our catalog, pulling asset hrefs per
          band, feeding them into a custom `torchgeo.datasets.
          RasterDataset` subclass. Revisit if #3670 merges.
- [ ] **Parallelization** (#3) — do this once the provider/format surface
      is stabilized, and designed around what we learned this session:
      naive `multiprocessing.map` over AOIs would reintroduce the exact
      memory-variance problem the size-cap/chunking work just fixed.
      Needs size-aware scheduling, not blind parallelism.

## Phase 3 — Breadth

- [ ] **More providers** (#1) — cheapest wins first: AWS Earth Search
      (free, STAC-native, Sentinel-2/Landsat) and anything already
      sitting in MPC's own catalog (NAIP, Copernicus DEM, Sentinel-1 RTC,
      WorldCover, VIIRS nighttime lights) are near-free additions given
      the existing `MPCSource`/`SENSOR_CONFIGS` architecture. Sentinel
      Hub/Copernicus Data Space is a genuinely new provider class, more
      like the Planet integration effort. (Not GEE, per earlier decision.)
- [ ] **More sources per provider** (#2) — expand MPC's `SENSOR_CONFIGS`
      (cheap, same pattern each time). Planet is the bigger lift here —
      currently only Basemaps/quads are wired up; their Orders/Data API
      for full-resolution scenes is a genuinely different, async
      (submit-order-then-poll) workflow, not a drop-in extension of the
      current quad-download code.

## Phase 4 — Output flexibility

- [ ] **NetCDF output + genuine temporal stacking** (#6 + #7, paired) —
      right now `temporal.enabled` produces N separate single-timestep
      chip files per AOI, not one stacked array with a real time
      dimension. NetCDF is the natural format for that (labeled time
      axis, CF-convention CRS, and `xarray`/`rioxarray` already do the
      heavy lifting since they're already dependencies) — worth
      confirming that's actually what "temporal stacks" means before
      building it: there's a real difference between "N files, one per
      step" (current) and "1 file, time as a dimension" (the likely
      intent).
- [ ] **Coordinate output formats** (#8) — solved by Phase 2 for STAC
      output; for anyone still on the plain-JSON path, a small
      `output.coord_format: centroid|bounds` option covers it.
