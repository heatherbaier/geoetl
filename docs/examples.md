# Examples

Four end-to-end walkthroughs, one per source geoetl supports today:
Sentinel-2 and Landsat (both via Microsoft Planetary Computer) against
Census-tract AOIs with ACS data joined on, Planet Basemaps against
point-based AOIs (site locations buffered to small polygons), and NAIP
(also via Microsoft Planetary Computer) against the same point-based
style of AOI, buffered much smaller given NAIP's far finer resolution.
Each one covers the same four steps: build the AOI, write the config,
run it, and verify the output.

A tip that applies to all four: don't point a first run at your whole
AOI set. Subset to a handful of rows, confirm the config and output look
right, then scale up:

```python
import geopandas as gpd

gdf = gpd.read_file("aois.shp")
gdf.head(5).to_file("aois_trial.shp")
```

Point `aoi.path` at the trial file for your first run, then swap back to
the full one once you've checked the output below.

::::{tab-set}

:::{tab-item} Sentinel-2

**The AOI: ACS-joined Census tracts**

Sentinel-2 composites are a natural fit for tract-level socioeconomic
modeling, so this example's AOI is a Census tract shapefile with an ACS
(American Community Survey) estimate joined on as the training label —
median household income (`B19013_001E` in ACS 5-year detailed tables),
though any numeric or categorical ACS variable works the same way.

1. Download tract boundaries for your area of interest from the Census
   Bureau's [TIGER/Line](https://www.census.gov/geographies/mapping-files/time-series/geo/tiger-line-file.html)
   shapefiles. These ship with a `GEOID` column.
2. Get the ACS estimate you want, keyed by the same `GEOID` — either via
   [data.census.gov](https://data.census.gov/)'s table downloads, or the
   Census API directly.
3. Join the two on `GEOID` and save as a single shapefile:

```python
import geopandas as gpd
import pandas as pd

tracts = gpd.read_file("tl_2023_04_tract.shp")       # Maricopa County, AZ tracts
acs = pd.read_csv("acs_income_by_tract.csv", dtype={"GEOID": str})

tracts = tracts.merge(acs[["GEOID", "median_income"]], on="GEOID", how="inner")
tracts.to_file("maricopa_tracts_income.shp")
```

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

**The AOI**

Reuse the same ACS-joined tract shapefile from the Sentinel-2 example —
the point here is that switching sources is a config change, not a new
AOI pipeline:

```yaml
aoi:
  path: maricopa_tracts_income.shp
```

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

**The AOI: point-based**

Planet Basemaps suits point-style AOIs well — site locations rather than
administrative boundaries. `clip_to_geometry` needs an areal geometry to
clip to, though, so points need a small buffer first:

```python
import geopandas as gpd

sites = gpd.read_file("sites.shp")            # point geometries, WGS84, with a site_id column

# Buffer in a metric CRS, then reproject back to WGS84 for geoetl.
buffered = sites.to_crs("EPSG:3857")
buffered["geometry"] = buffered.buffer(500)    # 500m radius around each site
buffered = buffered.to_crs("EPSG:4326")
buffered.to_file("sites_buffered.shp")
```

**The config**

```yaml
aoi:
  path: sites_buffered.shp

catalog:
  sensor: planet
  composite: global_monthly_2023_06_mosaic

auth:
  api_key: ${PLANET_API_KEY}

output:
  root: ./output/planet_example

params:
  uid_column: site_id
  label_column: null
  dataset_name: sites_planet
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
- `params.label_column: null` is fine when you don't have a label yet —
  the key must be present, but its value can be `None`.
- Output here is 4-band (RGB + alpha) `uint8` Web Mercator imagery —
  Planet's basemaps are already visually composited, not raw
  reflectance, so there's no band-selection or cloud-masking config
  (unlike the MPC sources above).

**Run it**

```bash
geoetl run --config planet_example.yml
```

**Verify the output**

```
./output/planet_example/
  chips/<site_id>.tif                   # one 4-band GeoTIFF per site
  quads/                                # cached Planet quads, reused across runs
  aoi_mapping.json
  sites_planet_coords.json
```

(No `_ys.json` label file here, since `label_column` was `null`.)

```python
import rioxarray as riox
import matplotlib.pyplot as plt
import numpy as np

chip = riox.open_rasterio("./output/planet_example/chips/site_0001.tif")
print(chip.shape, chip.dtype, int(chip.min()), int(chip.max()))

rgb = np.moveaxis(chip.values[:3], 0, -1)
plt.imshow(rgb)
```

A healthy chip is `uint8`, 4 bands, mostly non-zero (an all-zero chip
usually means the AOI fell outside the mosaic's coverage, or the quad
search bbox missed it).

:::

:::{tab-item} NAIP

**The AOI: point-based, buffered small**

NAIP's native resolution goes down to 0.3m — a buffer sized for Planet's
3-4.8m basemaps would cover a huge pixel count at this resolution, so
buffer tighter. The same site locations as the Planet example work, just
with a smaller radius:

```python
import geopandas as gpd

sites = gpd.read_file("sites.shp")            # point geometries, WGS84, with a site_id column

buffered = sites.to_crs("EPSG:3857")
buffered["geometry"] = buffered.buffer(50)     # 50m radius -- NAIP is CONUS-only, so check coverage
buffered = buffered.to_crs("EPSG:4326")
buffered.to_file("sites_buffered_naip.shp")
```

**The config**

```yaml
aoi:
  path: sites_buffered_naip.shp

catalog:
  sensor: mpc_naip
  start_date: "2010-01-01"
  end_date: "2023-12-31"

auth:
  mpc_api_key: null

output:
  root: ./output/naip_example

params:
  uid_column: site_id
  label_column: null
  dataset_name: sites_naip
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

**Run it**

```bash
geoetl run --config naip_example.yml
```

**Verify the output**

```
./output/naip_example/
  chips/<site_id>.tif                   # one 4-band GeoTIFF per site
  quads/                                # cached composites, reused across runs
  aoi_mapping.json
  sites_naip_coords.json
```

```python
import rioxarray as riox
import matplotlib.pyplot as plt
import numpy as np

chip = riox.open_rasterio("./output/naip_example/chips/site_0001.tif")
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
