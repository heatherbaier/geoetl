"""
NAIP (National Agriculture Imagery Program) imagery source for geoetl,
via Microsoft Planetary Computer.

Implements the ImagerySource interface (geoetl/io/base.py):

    - set_time_filter(year=, steps=, cadence=)
    - find_local_tiles(geom, quads_dir)
    - has_all_tiles(local_tiles, geom)          [inherited from ImagerySource]
    - download_tiles_for_geometry(geom, quads_dir)
    - clip_to_geometry(geom, out_path, quads_dir)

Deliberately NOT a subclass of MPCSource, despite using the same STAC
catalog and mirroring MPCSource's cached-composite contract (one
deterministically-named composite file per AOI in quads_dir): NAIP items
expose a single multi-band `image` asset rather than one asset per band,
have no eo:cloud_cover property or mask band, and -- confirmed live,
searching one point across 2010-2023 -- a date window wide enough to be
useful almost always spans multiple acquisition years at genuinely
different native resolutions (1.0m in 2015/2017, 0.6m in 2019/2021, 0.3m
in 2023 at the same location). There's no cloud-masking reason to blend
pixels across flights the way MPCSource's per-pixel median does, so this
picks the single most recent flight covering the AOI (or an explicit
pinned year) and merges only that flight's tiles -- never mixing
resolutions/CRSs from different years in one composite.

Auth: anonymous works for moderate volumes, same as MPCSource.
"""

import os

import geopandas as gpd
import planetary_computer as pc
import pystac_client
import rioxarray as riox
from rioxarray.merge import merge_arrays
from shapely.geometry import box, mapping

from geoetl.io.base import AOITooLargeError, ImagerySource

MPC_STAC_URL = "https://planetarycomputer.microsoft.com/api/stac/v1"
NAIP_COLLECTION = "naip"


class NAIPSource(ImagerySource):
    """
    NAIP source via Microsoft Planetary Computer.

    Parameters
    ----------
    out_root : str
        Root directory for output chips/quads (unused internally -- kept
        for signature compatibility with the other sources).
    year : int
        Year for the search window, used when start_date/end_date aren't
        given. A full calendar year is searched -- NAIP has no monthly
        cadence (it's an aerial survey flown every few years per state),
        so unlike MPCSource there's no `month` parameter.
    start_date, end_date : str or None
        Explicit ISO date overrides (YYYY-MM-DD) for the search window.
        Take priority over `year`. Widen this to span multiple
        acquisition cycles (e.g. "2010-01-01"/"2023-12-31") to let geoetl
        pick whichever flight is most recent -- see `naip_year` to pin a
        specific one instead.
    naip_year : int or None
        Pin a specific acquisition year (MPC's `naip:year` item property)
        instead of picking whichever is most recent within the search
        window. Use this once a dataset is built, to keep rebuilding it
        reproducible even if MPC later backfills a newer flight into the
        same search window.
    api_key : str or None
        MPC subscription key. Falls back to PC_SDK_SUBSCRIPTION_KEY env var.
    max_composite_mb : float
        Safety cap on estimated composite size before any pixel data is
        read, same idea as MPCSource's -- see AOITooLargeError. NAIP's
        much finer resolution (down to 0.3m, vs. 10-30m for Sentinel-2/
        Landsat) makes the same AOI far larger in pixel count, so this
        defaults lower than MPCSource's (8000MB); revisit once real chip
        sizes are measured on an actual run.
    output_format : str
        'tif' (default) or 'png'. If 'png', note that NAIP's native data
        is already uint8 (unlike the other sources' uint16), so the
        default `png_scale_divisor` (257, tuned for uint16 input) would
        crush it to near-black -- set `png_scale_divisor: 1` in that case.
    png_scale_divisor, png_scale_mode, png_scale_calibration_path
        See ImagerySource.write_chip / _get_png_divisor.
    """

    def __init__(self,
                 out_root,
                 year=2020,
                 start_date=None,
                 end_date=None,
                 naip_year=None,
                 api_key=None,
                 max_composite_mb=2000,
                 output_format="tif",
                 png_scale_divisor=257,
                 png_scale_mode="fixed",
                 png_scale_calibration_path=None):
        super().__init__(
            output_format=output_format,
            png_scale_divisor=png_scale_divisor,
            png_scale_mode=png_scale_mode,
            png_scale_calibration_path=png_scale_calibration_path,
        )

        self.out_root = out_root
        self.year = year
        self.start_date = start_date
        self.end_date = end_date
        self.naip_year = naip_year
        self.max_composite_mb = max_composite_mb

        api_key = api_key or os.environ.get("PC_SDK_SUBSCRIPTION_KEY")
        if api_key:
            pc.set_subscription_key(api_key)

        self._catalog = pystac_client.Client.open(
            MPC_STAC_URL,
            modifier=pc.sign_inplace,
        )

    # ------------------------------------------------------------------
    # set_time_filter -- same signature as the other sources, but NAIP
    # has no sub-year cadence, so `steps`/`cadence` are accepted and
    # ignored; only the year changes.
    # ------------------------------------------------------------------
    def set_time_filter(self, year=None, steps=None, cadence="monthly"):
        if not year:
            return
        self.year = year
        # Reset explicit date overrides; year now drives the window.
        self.start_date = None
        self.end_date = None
        print(f"🕓 NAIPSource time filter set to: {self.year}")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _build_date_range(self):
        """Return (start, end) ISO strings for the current time filter."""
        if self.start_date and self.end_date:
            return self.start_date, self.end_date
        return f"{self.year}-01-01", f"{self.year}-12-31"

    def _tile_path(self, geom):
        """Deterministic per-AOI composite filename -- mirrors
        MPCSource._tile_path's shape, fingerprinted on the search window
        and the naip_year pin (if any) instead of bands/cloud_cover_max,
        since those don't apply here."""
        c = geom.centroid
        start, end = self._build_date_range()
        pin = f"pin{self.naip_year}" if self.naip_year is not None else "latest"
        tag = f"mpc_naip_{start}_{end}_{pin}_{c.x:.4f}_{c.y:.4f}"
        tag = tag.replace("-", "n").replace(".", "p")
        return tag + ".tif"

    def _search_items(self, geom):
        """STAC search for NAIP items overlapping geom in the current
        time window. No cloud-cover query -- NAIP items have no
        eo:cloud_cover property (aerial imagery, nothing to filter)."""
        start, end = self._build_date_range()
        search = self._catalog.search(
            collections=[NAIP_COLLECTION],
            intersects=mapping(geom),
            datetime=f"{start}/{end}",
        )
        items = list(search.items())
        print(f"📦 {NAIP_COLLECTION} items for {start}..{end}: {len(items)}")
        return items

    @staticmethod
    def _item_year(item):
        naip_year = item.properties.get("naip:year")
        if naip_year is not None:
            return int(naip_year)
        return int(str(item.properties["datetime"])[:4])

    @staticmethod
    def _item_crs(item):
        """Return an 'EPSG:xxxx'-style CRS string for a NAIP item.

        Handles both the older `proj:epsg` (int) and newer `proj:code`
        (e.g. "EPSG:26912") projection-extension property names --
        confirmed live that pystac_client transparently migrates
        `proj:epsg` to `proj:code` when parsing newer STAC items, dropping
        the old key entirely, even though MPC's raw JSON response (and
        older cached items) still use `proj:epsg`.
        """
        epsg = item.properties.get("proj:epsg")
        if epsg:
            return f"EPSG:{epsg}"
        code = item.properties.get("proj:code")
        if code:
            return code
        return None

    def _select_flight(self, items):
        """Pick the items belonging to a single acquisition: the pinned
        naip_year if set, otherwise whichever year is most recent in the
        search results. Never mixes items from different years -- see
        this module's docstring for why."""
        if self.naip_year is not None:
            matching = [it for it in items if self._item_year(it) == self.naip_year]
            if not matching:
                raise RuntimeError(
                    f"No NAIP items found for pinned catalog.naip_year="
                    f"{self.naip_year} in the current search window over this AOI."
                )
            return matching

        latest_year = max(self._item_year(it) for it in items)
        return [it for it in items if self._item_year(it) == latest_year]

    def _build_composite(self, geom):
        """
        Pick the most recent (or pinned) flight covering geom, merge just
        that flight's tiles, and return the result as a single DataArray
        -- no masking, no scale factor, no time-reduction: NAIP's raw
        uint8 RGBIR passed straight through at its native resolution.
        """
        items = self._search_items(geom)
        if not items:
            raise RuntimeError(
                "No NAIP items found in the current time window over the AOI."
            )

        selected = self._select_flight(items)
        chosen_year = self._item_year(selected[0])
        print(f"🗓️  NAIP: using {len(selected)} tile(s) from the {chosen_year} flight")

        item_crs = self._item_crs(selected[0])
        if item_crs is None:
            raise RuntimeError(
                f"NAIP item {selected[0].id!r} has no proj:epsg or proj:code "
                f"property -- can't determine its native CRS."
            )

        geom_gdf = gpd.GeoSeries([geom], crs="EPSG:4326").to_crs(item_crs)
        minx, miny, maxx, maxy = geom_gdf.total_bounds

        # Safety cap, estimated from the AOI's footprint at this flight's
        # native resolution -- before any pixel data is actually read.
        # Mirrors MPCSource._build_composite's pre-load size check; see
        # this class's docstring for why NAIP needs it more, not less.
        gsd = selected[0].properties.get("gsd") or 1.0
        est_px_x = max(1, (maxx - minx) / gsd)
        est_px_y = max(1, (maxy - miny) / gsd)
        est_mb = (4 * est_px_x * est_px_y) / (1024 * 1024)  # 4 bands, 1 byte/px
        if est_mb > self.max_composite_mb:
            raise AOITooLargeError(
                f"Composite would be ~{est_mb:.0f} MB ({est_px_x:.0f}x"
                f"{est_px_y:.0f} px at {gsd}m/px) -- exceeds "
                f"max_composite_mb={self.max_composite_mb}. Likely an "
                f"outlier-sized AOI; revisit it separately rather than "
                f"attempting it at full resolution."
            )

        tiles = []
        for item in selected:
            href = item.assets["image"].href
            da = riox.open_rasterio(href, masked=False)
            # Windowed read -- clip_box on a rioxarray-opened remote COG
            # reads just this window, not the whole (often huge) tile.
            da = da.rio.clip_box(minx, miny, maxx, maxy)
            tiles.append(da)

        merged = merge_arrays(tiles) if len(tiles) > 1 else tiles[0]
        merged = merged.fillna(0).astype("uint8")
        merged = merged.assign_coords(band=["R", "G", "B", "NIR"])
        merged = merged.rio.write_crs(item_crs)
        return merged

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------
    def find_local_tiles(self, geom, quads_dir):
        """Return the cached composite path for this AOI, if present and
        its bounds overlap geom -- same deterministic lookup pattern as
        MPCSource.find_local_tiles."""
        local_tiles = []
        if not os.path.isdir(quads_dir):
            return local_tiles

        tile_path = os.path.join(quads_dir, self._tile_path(geom))
        if not os.path.isfile(tile_path):
            return local_tiles

        try:
            with riox.open_rasterio(tile_path) as r:
                tile_bounds = box(*r.rio.bounds())
                raster_crs = r.rio.crs
            geom_in_raster_crs = gpd.GeoSeries([geom], crs="EPSG:4326").to_crs(raster_crs).iloc[0]
            if tile_bounds.intersects(geom_in_raster_crs):
                local_tiles.append(tile_path)
        except Exception:
            # Skip a file we can't open as a raster.
            pass
        return local_tiles

    # has_all_tiles(local_tiles, geom) is inherited from ImagerySource.

    def download_tiles_for_geometry(self, geom, quads_dir):
        """Build a composite covering geom and write it to quads_dir.
        Returns the list of written tile paths (always 0 or 1)."""
        os.makedirs(quads_dir, exist_ok=True)

        fname = self._tile_path(geom)
        tile_path = os.path.join(quads_dir, fname)

        if os.path.isfile(tile_path):
            if self.is_valid_raster(tile_path):
                print(f"✅ Composite already cached: {fname}")
                return [tile_path]
            print(f"⚠️ Cached composite {fname} is invalid, rebuilding")
            os.remove(tile_path)

        try:
            composite = self._build_composite(geom)
        except AOITooLargeError:
            raise
        except RuntimeError as e:
            print(f"⚠️ Composite build failed: {e}")
            return []

        try:
            composite.rio.to_raster(tile_path, compress="deflate")
            print(f"✅ Wrote NAIP composite: {fname}")
            return [tile_path]
        except Exception as e:
            print(f"⚠️ Failed to write composite {fname}: {e}")
            return []

    def clip_to_geometry(self, geom, out_path, quads_dir):
        """Clip the cached composite to geom and write to out_path."""
        local_tiles = self.find_local_tiles(geom, quads_dir)

        if not local_tiles:
            local_tiles = self.download_tiles_for_geometry(geom, quads_dir)
        if not local_tiles:
            raise RuntimeError(
                f"No NAIP tiles available for geometry at {geom.centroid}"
            )

        rasters = [riox.open_rasterio(p) for p in local_tiles]
        try:
            merged = merge_arrays(rasters) if len(rasters) > 1 else rasters[0]
            raster_crs = merged.rio.crs
            geom_gdf = gpd.GeoSeries([geom], crs="EPSG:4326").to_crs(raster_crs)
            raster_dtype = merged.dtype
            clipped = merged.rio.clip(geom_gdf.geometry, geom_gdf.crs, drop=True)
            # See MPCSource.clip_to_geometry: rio.clip() fills pixels
            # outside the polygon with NaN (promoting to float64) when no
            # nodata is declared -- fillna + restore the original dtype.
            clipped = clipped.fillna(0).astype(raster_dtype)

            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            self.write_chip(clipped, out_path)
        finally:
            for r in rasters:
                r.close()
        return out_path
