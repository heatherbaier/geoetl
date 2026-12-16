# Examples

Four end-to-end walkthroughs, one per source geoetl supports today:
Sentinel-2 and Landsat (both via Microsoft Planetary Computer), Planet
Basemaps, and NAIP (also via Microsoft Planetary Computer). All four
share one small AOI file, built once below, so switching sources is
just a config change — not a new AOI pipeline each time. Each
walkthrough then covers the same three steps on top of it: write the
config, run it, and verify the output.

## Build the example AOI

The shared AOI is a Census tract shapefile for Maricopa County, AZ,
with an ACS (American Community Survey) estimate joined on as a
training label — median household income (`B19013_001E` in ACS 5-year
detailed tables), though any numeric or categorical ACS variable works
the same way — subset down to about 10 tracts, so every example below
runs in a minute or two rather than however long it'd take to pull
imagery for a whole county.

1. Download tract boundaries for your area of interest from the Census
   Bureau's [TIGER/Line](https://www.census.gov/geographies/mapping-files/time-series/geo/tiger-line-file.html)
   shapefiles. These ship with a `GEOID` column.
2. Get the ACS estimate you want, keyed by the same `GEOID` — either via
   [data.census.gov](https://data.census.gov/)'s table downloads, or the
   Census API directly.
3. Join the two on `GEOID`, subset to a handful of tracts, and save as a
   single shapefile:

```python
import geopandas as gpd
import pandas as pd

tracts = gpd.read_file("tl_2023_04_tract.shp")       # Maricopa County, AZ tracts
acs = pd.read_csv("acs_income_by_tract.csv", dtype={"GEOID": str})

tracts = tracts.merge(acs[["GEOID", "median_income"]], on="GEOID", how="inner")
tracts = tracts.head(10)                              # ~10 tracts is plenty for these examples
tracts.to_file("maricopa_tracts_income.shp")
```

Every example below points `aoi.path` at this one file. The same
subset-before-you-scale-up idea applies to your own real AOI set:
confirm the config and output look right against a handful of rows
first (exactly what this file already is), then point `aoi.path` back
at the full one once you've checked the output below.

::::{tab-set}

:::{tab-item} Sentinel-2

**The config**

```yaml
aoi:
  path: maricopa_tracts_income.shp

catalog:
  sensor: mpc_sentinel2
  start_date: "2023-06-01"
  end_date: "2023-06-30"
  cloud_cover_max: 20
  mask_clouds: true

auth:
  mpc_api_key: null

output:
  root: ./output/sentinel2_example

params:
  uid_column: GEOID
  label_column: median_income
  dataset_name: maricopa_tracts_s2
```

Sentinel-2-specific pieces worth calling out:

- `catalog.sensor: mpc_sentinel2` — Microsoft Planetary Computer's
  Sentinel-2 L2A (surface reflectance) collection, searched and
  cloud-masked automatically.
- `start_date`/`end_date` bound the search window; every matching scene
  (below `cloud_cover_max`) gets SCL cloud-masked and median-composited
  per tract. Omit these and use `year`/`month` instead for a simpler
  single-month window.
- No `catalog.bands` override here, so each chip defaults to 3 bands —
  `["B04", "B03", "B02"]` (red/green/blue), already in display order.
  Add more band names (e.g. `"B08"` for NIR) to pull additional spectral
  bands for a model that wants them.
- `auth.mpc_api_key: null` — anonymous access works for moderate volumes;
  see {doc}`installation` for setting a real key at higher throughput.

**Run it**

```bash
geoetl run --config sentinel2_example.yml
```

**Verify the output**

```
./output/sentinel2_example/
  chips/<GEOID>.tif                     # one 3-band GeoTIFF per tract
  quads/                                # cached composites, reused across runs
  aoi_mapping.json
  maricopa_tracts_s2_ys.json            # {chip_path: median_income}
  maricopa_tracts_s2_coords.json
```

Open one chip to confirm it looks right — real reflectance values, not
all-zero or all-nodata:

```python
import rioxarray as riox
import matplotlib.pyplot as plt
import numpy as np

chip = riox.open_rasterio("./output/sentinel2_example/chips/04013010101.tif")
print(chip.shape, chip.dtype, float(chip.min()), float(chip.max()))

rgb = np.moveaxis(chip.values, 0, -1) / chip.values.max()
plt.imshow(rgb)
```

A healthy chip is `uint16`, mostly non-zero, with a sensible reflectance
range (values up to a few thousand, scaled ×10000 from raw surface
reflectance) — all-zero usually means no cloud-free scene was found in
the window, worth widening `start_date`/`end_date` or raising
`cloud_cover_max`.

:::

:::{tab-item} Landsat

**The config**

```yaml
aoi:
  path: maricopa_tracts_income.shp

catalog:
  sensor: mpc_landsat8
  start_date: "2023-06-01"
  end_date: "2023-06-30"
  cloud_cover_max: 20

auth:
  mpc_api_key: null

output:
  root: ./output/landsat_example

params:
  uid_column: GEOID
  label_column: median_income
  dataset_name: maricopa_tracts_landsat
```

Landsat-specific pieces:

- `catalog.sensor: mpc_landsat8` — Landsat Collection 2 Level-2, filtered
  to the `landsat-8`/`landsat-9` platforms. Use `mpc_landsat5` instead
  for older (pre-2013) imagery.
- Default bands are different from Sentinel-2's: `["swir22", "swir16",
  "nir08", "red", "green", "blue"]`, in that order — 6 bands, not in RGB
  display order. For a quick true-color check instead of the full
  6-band set, override `catalog.bands` to just the visible ones:

  ```yaml
  catalog:
    sensor: mpc_landsat8
    bands: ["red", "green", "blue"]
  ```

- 30m native resolution vs. Sentinel-2's 10m — the same tract produces
  roughly a 9th as many pixels.

**Run it**

```bash
geoetl run --config landsat_example.yml
```

**Verify the output**

Same file layout as the Sentinel-2 example, under `./output/landsat_example/`.
Open a chip and compare shapes against the Sentinel-2 run on the same
tract — same ground footprint, far fewer pixels:

```python
import rioxarray as riox

chip = riox.open_rasterio("./output/landsat_example/chips/04013010101.tif")
print(chip.shape, chip.dtype, float(chip.min()), float(chip.max()))
```

:::

:::{tab-item} Planet Basemaps

**The config**

```yaml
aoi:
  path: maricopa_tracts_income.shp

catalog:
  sensor: planet
  composite: global_monthly_2023_06_mosaic

auth:
  api_key: ${PLANET_API_KEY}

output:
  root: ./output/planet_example

params:
  uid_column: GEOID
  label_column: median_income
  dataset_name: maricopa_tracts_planet
```

Planet-specific pieces:

- `catalog.composite` names an exact Planet mosaic, not a date range —
  `global_monthly_YYYY_MM_mosaic` or `global_quarterly_YYYYqN_mosaic`.
  List what your account has access to via Planet's
  [mosaics API](https://docs.planet.com/develop/apis/basemaps/reference/)
  if you're not sure of the exact name.
- `auth.api_key: ${PLANET_API_KEY}` — geoetl expands `${VAR}` from the
  environment at load time, so the key itself never needs to live in the
  config file. See {doc}`installation` for setting it.
- `params.label_column` doesn't have to point at a real column — `null`
  is fine when you don't have a label yet (the key must be present, but
  its value can be `None`); this example happens to have one already
  joined on, so it uses it.
- Output here is 4-band (RGB + alpha) `uint8` Web Mercator imagery —
  Planet's basemaps are already visually composited, not raw
  reflectance, so there's no band-selection or cloud-masking config
  (unlike the MPC sources above).
- This example uses the same tract polygons as Sentinel-2/Landsat, but
  Planet Basemaps works just as well against point-style AOIs — site
  locations rather than administrative boundaries. See the NAIP tab's
  point-buffering variant below; the same `buffer()` pattern applies to
  any source, not just NAIP.

**Run it**

```bash
geoetl run --config planet_example.yml
```

**Verify the output**

```
./output/planet_example/
  chips/<GEOID>.tif                     # one 4-band GeoTIFF per tract
  quads/                                # cached Planet quads, reused across runs
  aoi_mapping.json
  maricopa_tracts_planet_ys.json
  maricopa_tracts_planet_coords.json
```

```python
import rioxarray as riox
import matplotlib.pyplot as plt
import numpy as np

chip = riox.open_rasterio("./output/planet_example/chips/04013010101.tif")
print(chip.shape, chip.dtype, int(chip.min()), int(chip.max()))

rgb = np.moveaxis(chip.values[:3], 0, -1)
plt.imshow(rgb)
```

A healthy chip is `uint8`, 4 bands, mostly non-zero (an all-zero chip
usually means the AOI fell outside the mosaic's coverage, or the quad
search bbox missed it).

:::

:::{tab-item} NAIP

**The config**

```yaml
aoi:
  path: maricopa_tracts_income.shp

catalog:
  sensor: mpc_naip
  start_date: "2010-01-01"
  end_date: "2023-12-31"

auth:
  mpc_api_key: null

output:
  root: ./output/naip_example

params:
  uid_column: GEOID
  label_column: median_income
  dataset_name: maricopa_tracts_naip
```

NAIP-specific pieces:

- `catalog.sensor: mpc_naip` — no `cloud_cover_max`, `mask_clouds`, or
  `bands` here (none apply: aerial imagery has no clouds to mask, and
  items expose one multi-band asset rather than a per-band list to
  select from).
- `start_date`/`end_date` here is deliberately wide (2010-2023), not a
  single month — NAIP is flown every few years per state, so a realistic
  window almost always spans several acquisition years at different
  native resolutions. geoetl picks the single most recent flight
  covering each AOI automatically and never blends pixels across years.
  Pin a specific flight instead — e.g. for reproducibility once a dataset
  is built — with an explicit `catalog.naip_year: 2021`.
- Output is 4-band `uint8` (R/G/B/NIR) at whatever resolution that
  flight was captured at — no forced resampling. If you switch
  `output.format` to `png`, set `output.png_scale_divisor: 1`: the
  default divisor (257) is tuned for the other sources' `uint16` data and
  would crush NAIP's already-8-bit values to near-black.

**A resolution caveat, and a point-based alternative**

NAIP's native resolution goes down to 0.3m — far finer than the other
three sources (3-30m). Most of this example's tracts fit comfortably
under the default `max_composite_mb: 2000` safety cap, but a larger,
less-dense tract can get big enough in pixel count to trip
`AOITooLargeError` at this resolution. That's not fatal to the run —
`pipeline.py` catches it per-AOI, logs a skip, and moves on to the next
one — but it does mean that tract's chip is simply missing from the
output.

If you hit that regularly, or if your own data is point locations rather
than administrative polygons in the first place, buffer points to a
small radius instead of using the full tract:

```python
import geopandas as gpd

sites = gpd.read_file("sites.shp")            # point geometries, WGS84, with a site_id column

# Buffer in a metric CRS, then reproject back to WGS84 for geoetl.
buffered = sites.to_crs("EPSG:3857")
buffered["geometry"] = buffered.buffer(50)     # 50m radius -- small, given NAIP's 0.3-1m resolution
buffered = buffered.to_crs("EPSG:4326")
buffered.to_file("sites_buffered_naip.shp")
```

Point `aoi.path` at `sites_buffered_naip.shp` and `params.uid_column` at
`site_id` instead of `GEOID` if you go this route. The config above uses
the shared tract file as-is, for consistency with the other three
examples — swap in the buffered version if size is an issue for your
AOIs.

**Run it**

```bash
geoetl run --config naip_example.yml
```

**Verify the output**

```
./output/naip_example/
  chips/<GEOID>.tif                      # one 4-band GeoTIFF per tract
  quads/                                 # cached composites, reused across runs
  aoi_mapping.json
  maricopa_tracts_naip_ys.json
  maricopa_tracts_naip_coords.json
```

```python
import rioxarray as riox
import matplotlib.pyplot as plt
import numpy as np

chip = riox.open_rasterio("./output/naip_example/chips/04013010101.tif")
print(chip.shape, chip.dtype, int(chip.min()), int(chip.max()))

rgb = np.moveaxis(chip.values[:3], 0, -1)      # drop the 4th (NIR) band for display
plt.imshow(rgb)
```

A healthy chip is `uint8`, 4 bands, mostly non-zero. An all-zero chip
usually means the AOI falls outside NAIP's CONUS + HI/PR/VI coverage, or
outside the `start_date`/`end_date` window entirely.

:::

::::

## Next steps

- {doc}`concepts` — the caching/resumability model these examples rely on
- {doc}`quickstart` — a closer look at a single production Sentinel-2 config
- *Configuration Reference* (coming soon) — every config option, not just the ones used here
