"""Tests for NAIPSource-specific logic.

NAIPSource reads pixel data directly from each STAC item's signed asset
href via rioxarray (not odc.stac.stac_load, since there's no time-
dimension reduction across many scenes -- just merging a handful of
same-flight tiles). riox.open_rasterio's remote reads go through GDAL's
own HTTP machinery, not `requests`, so `responses` can't reach them (same
boundary as PlanetBasemapSource's old urlretrieve call -- see
TESTING_PLAN.md); that one call is monkeypatched directly. Everything
STAC-API-bound (the root catalog open, _search_items) goes through
`requests`/pystac_client and is mocked with `responses` as usual.
"""

import json
import os

import pytest
import responses
import rioxarray as riox
from shapely.geometry import Point, box

import geoetl.io.naip as naip_module
from geoetl.io.base import AOITooLargeError
from geoetl.io.naip import NAIPSource
from tests.conftest import make_raster_dataarray

MPC_STAC_URL = "https://planetarycomputer.microsoft.com/api/stac/v1"

ROOT_CATALOG = {
    "type": "Catalog",
    "id": "microsoft-pc",
    "stac_version": "1.0.0",
    "description": "fake root catalog for tests",
    "conformsTo": [
        "https://api.stacspec.org/v1.0.0/core",
        "https://api.stacspec.org/v1.0.0/item-search",
        "https://api.stacspec.org/v1.0.0/item-search#query",
        "https://api.stacspec.org/v1.0.0/ogcapi-features",
    ],
    "links": [
        {"rel": "self", "href": MPC_STAC_URL, "type": "application/json"},
        {"rel": "root", "href": MPC_STAC_URL, "type": "application/json"},
        {"rel": "search", "href": f"{MPC_STAC_URL}/search", "type": "application/geo+json", "method": "GET"},
        {"rel": "search", "href": f"{MPC_STAC_URL}/search", "type": "application/geo+json", "method": "POST"},
    ],
}


def naip_stac_item(item_id, naip_year, gsd=0.6, epsg=4326, datetime_=None):
    return {
        "type": "Feature",
        "stac_version": "1.0.0",
        "id": item_id,
        "collection": "naip",
        "geometry": {"type": "Point", "coordinates": [10.0, 20.0]},
        "bbox": [9.0, 19.0, 11.0, 21.0],
        "properties": {
            "datetime": datetime_ or f"{naip_year}-06-15T00:00:00Z",
            "naip:year": naip_year,
            "gsd": gsd,
            "proj:epsg": epsg,
        },
        "links": [],
        "assets": {"image": {"href": f"https://fake/{item_id}.tif", "type": "image/tiff"}},
    }


def stac_feature_collection(items):
    return {"type": "FeatureCollection", "stac_version": "1.0.0", "features": items, "links": []}


@pytest.fixture
def mocked_mpc_catalog():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as rsps:
        rsps.add(responses.GET, MPC_STAC_URL, json=ROOT_CATALOG, status=200)
        yield rsps


@pytest.fixture
def naip_source_factory(mocked_mpc_catalog):
    def _make(**kwargs):
        return NAIPSource(out_root="/unused", **kwargs)

    return _make


# ---------------------------------------------------------------------------
# _search_items -- no cloud-cover query, unlike MPCSource
# ---------------------------------------------------------------------------

def test_search_items_sends_no_cloud_cover_query(naip_source_factory, mocked_mpc_catalog):
    source = naip_source_factory(year=2021)
    mocked_mpc_catalog.add(
        responses.POST, f"{MPC_STAC_URL}/search", json=stac_feature_collection([]), status=200
    )

    source._search_items(Point(10.0, 20.0))

    search_call = [c for c in mocked_mpc_catalog.calls if c.request.method == "POST"][0]
    sent = json.loads(search_call.request.body)
    assert sent["collections"] == ["naip"]
    assert "query" not in sent
    assert sent["datetime"].startswith("2021-01-01")


def test_search_items_parses_returned_items(naip_source_factory, mocked_mpc_catalog):
    source = naip_source_factory()
    mocked_mpc_catalog.add(
        responses.POST,
        f"{MPC_STAC_URL}/search",
        json=stac_feature_collection([naip_stac_item("a", 2021), naip_stac_item("b", 2021)]),
        status=200,
    )

    items = source._search_items(Point(10.0, 20.0))

    assert sorted(i.id for i in items) == ["a", "b"]


# ---------------------------------------------------------------------------
# _select_flight / _item_year -- the "pick latest, never blend years" logic
# ---------------------------------------------------------------------------

class _FakeItem:
    """Duck-typed stand-in for a pystac.Item -- _select_flight/_item_year
    only touch .id and .properties, so that's all this needs to provide."""

    def __init__(self, id, properties):
        self.id = id
        self.properties = properties


def _fake_items(years):
    return [_FakeItem(f"item-{y}-{i}", {"naip:year": y}) for i, y in enumerate(years)]


def test_select_flight_picks_the_most_recent_year_by_default(naip_source_factory):
    source = naip_source_factory()
    items = _fake_items([2015, 2017, 2019, 2021, 2023, 2021])

    selected = source._select_flight(items)

    assert {it.properties["naip:year"] for it in selected} == {2023}


def test_select_flight_keeps_every_tile_from_the_selected_year(naip_source_factory):
    source = naip_source_factory()
    items = _fake_items([2019, 2019, 2019, 2021])

    selected = source._select_flight(items)

    assert len(selected) == 1  # only the single 2021 item
    assert selected[0].properties["naip:year"] == 2021


def test_select_flight_honors_a_pinned_naip_year(naip_source_factory):
    source = naip_source_factory(naip_year=2017)
    items = _fake_items([2015, 2017, 2017, 2019, 2021, 2023])

    selected = source._select_flight(items)

    assert {it.properties["naip:year"] for it in selected} == {2017}
    assert len(selected) == 2


def test_select_flight_raises_when_pinned_year_has_no_items(naip_source_factory):
    source = naip_source_factory(naip_year=1999)
    items = _fake_items([2015, 2017])

    with pytest.raises(RuntimeError, match="naip_year=1999"):
        source._select_flight(items)


def test_item_year_falls_back_to_datetime_when_naip_year_absent():
    item = _FakeItem("x", {"datetime": "2021-06-15T00:00:00Z"})
    assert NAIPSource._item_year(item) == 2021


# ---------------------------------------------------------------------------
# _build_composite -- "no items" and the memory size-cap trigger
# ---------------------------------------------------------------------------

def test_build_composite_raises_a_runtime_error_when_no_items_found(naip_source_factory, mocked_mpc_catalog):
    source = naip_source_factory()
    mocked_mpc_catalog.add(
        responses.POST, f"{MPC_STAC_URL}/search", json=stac_feature_collection([]), status=200
    )

    with pytest.raises(RuntimeError, match="No NAIP items found"):
        source._build_composite(Point(10.0, 20.0))


def test_build_composite_raises_when_estimated_size_exceeds_the_cap(naip_source_factory, mocked_mpc_catalog):
    # A 2 degree x 2 degree AOI (~tens of km on a side once reprojected
    # into a real, metres-based UTM zone) at gsd=0.3m is comfortably over
    # the 2000 MB default max_composite_mb, estimated purely from
    # properties -- no pixel data is read before this check runs.
    source = naip_source_factory()
    mocked_mpc_catalog.add(
        responses.POST,
        f"{MPC_STAC_URL}/search",
        json=stac_feature_collection([naip_stac_item("big", 2023, gsd=0.3, epsg=32612)]),
        status=200,
    )

    with pytest.raises(AOITooLargeError):
        source._build_composite(box(9.0, 19.0, 11.0, 21.0))


def test_build_composite_raises_when_item_has_no_epsg(naip_source_factory, mocked_mpc_catalog):
    source = naip_source_factory()
    item = naip_stac_item("a", 2021)
    del item["properties"]["proj:epsg"]
    mocked_mpc_catalog.add(
        responses.POST, f"{MPC_STAC_URL}/search", json=stac_feature_collection([item]), status=200
    )

    with pytest.raises(RuntimeError, match="proj:epsg"):
        source._build_composite(Point(10.0, 20.0))


class _FakeCrsItem:
    def __init__(self, properties):
        self.properties = properties


@pytest.mark.parametrize(
    "properties,expected",
    [
        ({"proj:epsg": 26912}, "EPSG:26912"),
        ({"proj:code": "EPSG:26912"}, "EPSG:26912"),
        ({"proj:epsg": 26912, "proj:code": "EPSG:26913"}, "EPSG:26912"),
        ({}, None),
    ],
)
def test_item_crs_handles_both_epsg_and_code_properties(properties, expected):
    # Live-verified regression: pystac_client migrates newer STAC items'
    # `proj:epsg` (int) to `proj:code` (e.g. "EPSG:26912") and drops the
    # old key entirely -- confirmed against a real NAIP item from MPC
    # that only carries proj:code. _item_crs must handle both, preferring
    # proj:epsg when (as with older cached items) both are present.
    assert NAIPSource._item_crs(_FakeCrsItem(properties)) == expected


def test_build_composite_uses_proj_code_when_proj_epsg_is_absent(naip_source_factory, mocked_mpc_catalog, monkeypatch):
    # Regression for the live failure: a real NAIP item from MPC had no
    # proj:epsg at all, only proj:code="EPSG:26912" (pystac_client's
    # migration of the projection extension), and _build_composite raised
    # "no proj:epsg property" even though the CRS was determinable.
    source = naip_source_factory()
    item = naip_stac_item("coded", 2023, gsd=0.3, epsg=32612)
    del item["properties"]["proj:epsg"]
    item["properties"]["proj:code"] = "EPSG:32612"
    mocked_mpc_catalog.add(
        responses.POST, f"{MPC_STAC_URL}/search", json=stac_feature_collection([item]), status=200
    )

    def fake_open_rasterio(href, masked=False):
        # Bounds in real EPSG:32612 metres covering the small AOI below
        # (its WGS84->UTM-reprojected bounds, with margin).
        return make_raster_dataarray(
            bounds=(7609800.0, 16076300.0, 7610450.0, 16076900.0),
            shape=(4, 10, 10),
            crs="EPSG:32612",
            dtype="uint8",
            fill=100,
        )

    monkeypatch.setattr(naip_module.riox, "open_rasterio", fake_open_rasterio)

    # A small AOI -- reprojecting into the item's real UTM CRS (unlike the
    # size-cap test above, which deliberately uses a huge one) so this
    # stays under max_composite_mb and exercises the merge/CRS path.
    result = source._build_composite(box(9.999, 19.999, 10.001, 20.001))
    assert result.rio.crs.to_epsg() == 32612


# ---------------------------------------------------------------------------
# _build_composite -- the real merge/fillna/dtype/CRS path
# ---------------------------------------------------------------------------
# riox.open_rasterio is monkeypatched to return real (in-memory) rioxarray
# DataArrays keyed by href, so clip_box/merge_arrays/fillna/astype all run
# for real -- only the remote fetch itself is faked.

def test_build_composite_merges_only_the_latest_years_tiles(naip_source_factory, mocked_mpc_catalog, monkeypatch):
    source = naip_source_factory()
    old_item = naip_stac_item("old", 2019, gsd=0.6)
    new_west = naip_stac_item("new_west", 2023, gsd=0.3)
    new_east = naip_stac_item("new_east", 2023, gsd=0.3)
    mocked_mpc_catalog.add(
        responses.POST,
        f"{MPC_STAC_URL}/search",
        json=stac_feature_collection([old_item, new_west, new_east]),
        status=200,
    )

    fake_rasters = {
        "https://fake/old.tif": make_raster_dataarray(
            bounds=(9.0, 19.0, 11.0, 21.0), shape=(4, 20, 20), dtype="uint8", fill=99
        ),
        "https://fake/new_west.tif": make_raster_dataarray(
            bounds=(9.0, 19.0, 10.0, 21.0), shape=(4, 20, 10), dtype="uint8", fill=50
        ),
        "https://fake/new_east.tif": make_raster_dataarray(
            bounds=(10.0, 19.0, 11.0, 21.0), shape=(4, 20, 10), dtype="uint8", fill=60
        ),
    }
    opened = []

    def fake_open_rasterio(href, **kwargs):
        opened.append(href)
        return fake_rasters[href]

    monkeypatch.setattr(naip_module.riox, "open_rasterio", fake_open_rasterio)

    result = source._build_composite(box(9.5, 19.5, 10.5, 20.5))

    # Only the 2023 (latest) tiles were opened -- the 2019 one never touched.
    assert "https://fake/old.tif" not in opened
    assert set(opened) == {"https://fake/new_west.tif", "https://fake/new_east.tif"}
    assert result.dtype == "uint8"
    assert list(result.coords["band"].values) == ["R", "G", "B", "NIR"]
    # Both halves of the merge are present (a thin 0 seam is possible here
    # since these two synthetic fixtures don't share a common pixel grid
    # the way real, same-flight NAIP tiles do -- harmless fillna(0) at the
    # boundary, not a merge bug).
    values = set(result.values.ravel().tolist())
    assert {50, 60} <= values <= {0, 50, 60}


def test_build_composite_respects_naip_year_pin_over_latest(naip_source_factory, mocked_mpc_catalog, monkeypatch):
    source = naip_source_factory(naip_year=2019)
    old_item = naip_stac_item("old", 2019, gsd=0.6)
    new_item = naip_stac_item("new", 2023, gsd=0.3)
    mocked_mpc_catalog.add(
        responses.POST,
        f"{MPC_STAC_URL}/search",
        json=stac_feature_collection([old_item, new_item]),
        status=200,
    )
    fake_raster = make_raster_dataarray(bounds=(9.0, 19.0, 11.0, 21.0), shape=(4, 20, 20), dtype="uint8", fill=7)
    monkeypatch.setattr(naip_module.riox, "open_rasterio", lambda href, **kw: fake_raster)

    result = source._build_composite(box(9.5, 19.5, 10.5, 20.5))

    assert (result.values == 7).all()


# ---------------------------------------------------------------------------
# find_local_tiles -- deterministic per-AOI cache lookup (same shape as
# MPCSource's, including the CRS-reprojection fix)
# ---------------------------------------------------------------------------

def test_find_local_tiles_returns_empty_list_when_quads_dir_missing(naip_source_factory, tmp_path):
    source = naip_source_factory()
    assert source.find_local_tiles(Point(10.0, 20.0), str(tmp_path / "missing")) == []


def test_find_local_tiles_finds_the_deterministic_cache_path(naip_source_factory, tmp_path, make_raster):
    source = naip_source_factory()
    geom = box(9.5, 19.5, 10.5, 20.5)
    expected_name = source._tile_path(geom)
    make_raster(expected_name, bounds=(9.0, 19.0, 11.0, 21.0))

    found = source.find_local_tiles(geom, str(tmp_path))

    assert found == [os.path.join(str(tmp_path), expected_name)]


def test_find_local_tiles_finds_a_cache_written_in_a_different_crs(naip_source_factory, tmp_path, make_raster):
    source = naip_source_factory()
    geom = box(-112.08, 33.44, -112.06, 33.46)
    expected_name = source._tile_path(geom)
    make_raster(
        expected_name,
        bounds=(399500.0, 3700500.0, 401600.0, 3702900.0),
        crs="EPSG:32612",
    )

    found = source.find_local_tiles(geom, str(tmp_path))

    assert found == [os.path.join(str(tmp_path), expected_name)]


def test_tile_path_differs_for_pinned_vs_latest_year(naip_source_factory):
    pinned = naip_source_factory(naip_year=2019)
    latest = naip_source_factory()
    geom = Point(10.0, 20.0)

    assert pinned._tile_path(geom) != latest._tile_path(geom)


def test_tile_path_is_stable_for_the_same_config(naip_source_factory):
    source = naip_source_factory(naip_year=2019)
    geom = Point(10.0, 20.0)
    assert source._tile_path(geom) == source._tile_path(geom)


# ---------------------------------------------------------------------------
# download_tiles_for_geometry -- the composite cache lifecycle
# ---------------------------------------------------------------------------

def test_download_reuses_a_valid_cached_composite_without_rebuilding(naip_source_factory, tmp_path, make_raster, monkeypatch):
    source = naip_source_factory()
    geom = Point(10.0, 20.0)
    tile_path = os.path.join(str(tmp_path), source._tile_path(geom))
    make_raster(source._tile_path(geom), bounds=(9.0, 19.0, 11.0, 21.0))

    monkeypatch.setattr(source, "_build_composite", lambda g: (_ for _ in ()).throw(AssertionError("should not rebuild")))

    result = source.download_tiles_for_geometry(geom, str(tmp_path))

    assert result == [tile_path]


def test_download_rebuilds_a_truncated_cached_composite(naip_source_factory, tmp_path, monkeypatch):
    source = naip_source_factory()
    geom = Point(10.0, 20.0)
    tile_path = os.path.join(str(tmp_path), source._tile_path(geom))
    os.makedirs(str(tmp_path), exist_ok=True)
    with open(tile_path, "wb") as f:
        f.write(b"truncated, not a real tiff")

    rebuilt = make_raster_dataarray(bounds=(9.0, 19.0, 11.0, 21.0), dtype="uint8", fill=42)
    monkeypatch.setattr(source, "_build_composite", lambda g: rebuilt)

    result = source.download_tiles_for_geometry(geom, str(tmp_path))

    assert result == [tile_path]
    with riox.open_rasterio(tile_path) as written:
        assert (written.values == 42).all()


def test_download_lets_aoi_too_large_propagate(naip_source_factory, tmp_path, monkeypatch):
    source = naip_source_factory()

    def boom(geom):
        raise AOITooLargeError("too big")

    monkeypatch.setattr(source, "_build_composite", boom)

    with pytest.raises(AOITooLargeError):
        source.download_tiles_for_geometry(Point(10.0, 20.0), str(tmp_path))


def test_download_returns_empty_list_when_build_fails_with_a_runtime_error(naip_source_factory, tmp_path, monkeypatch):
    source = naip_source_factory()

    def boom(geom):
        raise RuntimeError("no items found")

    monkeypatch.setattr(source, "_build_composite", boom)

    assert source.download_tiles_for_geometry(Point(10.0, 20.0), str(tmp_path)) == []


# ---------------------------------------------------------------------------
# clip_to_geometry -- the float64/black-output regression, same fix as
# MPCSource/PlanetBasemapSource
# ---------------------------------------------------------------------------

def test_clip_restores_original_dtype_with_no_nan_leakage(naip_source_factory, tmp_path, make_raster):
    source = naip_source_factory()
    geom = box(9.9995, 19.9995, 10.0005, 20.0005)
    tile_name = source._tile_path(geom)
    make_raster(
        tile_name,
        bounds=(9.99, 19.99, 10.01, 20.01),
        shape=(4, 30, 30),
        crs="EPSG:4326",
        dtype="uint8",
        fill=200,
    )

    out_path = tmp_path / "chip.tif"
    source.clip_to_geometry(geom, str(out_path), str(tmp_path))

    with riox.open_rasterio(str(out_path)) as chip:
        assert chip.dtype == "uint8"
        assert (chip.values == 200).all()


def test_clip_raises_when_nothing_is_cached_and_build_fails(naip_source_factory, tmp_path, monkeypatch):
    source = naip_source_factory()
    monkeypatch.setattr(source, "_build_composite", lambda g: (_ for _ in ()).throw(RuntimeError("no items")))

    with pytest.raises(RuntimeError, match="No NAIP tiles available"):
        source.clip_to_geometry(Point(10.0, 20.0), str(tmp_path / "chip.tif"), str(tmp_path))


# ---------------------------------------------------------------------------
# set_time_filter
# ---------------------------------------------------------------------------

def test_set_time_filter_updates_year(naip_source_factory):
    source = naip_source_factory(year=2020)
    source.set_time_filter(year=2022, steps=[6], cadence="monthly")
    assert source.year == 2022


def test_set_time_filter_is_a_noop_without_a_year(naip_source_factory):
    source = naip_source_factory(year=2020)
    source.set_time_filter(year=None)
    assert source.year == 2020


def test_set_time_filter_clears_explicit_date_overrides(naip_source_factory):
    source = naip_source_factory(start_date="2019-01-01", end_date="2019-12-31")
    source.set_time_filter(year=2021, steps=[1])
    assert source.start_date is None
    assert source.end_date is None


# ---------------------------------------------------------------------------
# constructor
# ---------------------------------------------------------------------------

def test_naip_year_defaults_to_none(naip_source_factory):
    assert naip_source_factory().naip_year is None


def test_explicit_api_key_is_set_on_the_pc_module(naip_source_factory, monkeypatch):
    calls = []
    monkeypatch.setattr(naip_module.pc, "set_subscription_key", lambda key: calls.append(key))
    naip_source_factory(api_key="a-real-key")
    assert calls == ["a-real-key"]


def test_build_date_range_uses_explicit_overrides_when_given(naip_source_factory):
    source = naip_source_factory(start_date="2019-06-01", end_date="2019-08-31")
    assert source._build_date_range() == ("2019-06-01", "2019-08-31")
