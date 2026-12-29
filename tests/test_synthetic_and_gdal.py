"""Exercise the reader and its public GIS interfaces with independent fixtures."""

import csv
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from math import pi, sqrt
from pathlib import Path
from xml.etree import ElementTree

import numpy as np
import pytest
from synthetic_gdb import build_gdb, ipj

from gdb_reader import (
    CrsInfo,
    GdbError,
    UnsupportedGdbFeatureError,
    iter_line_features,
    iter_point_features,
    open_gdb,
    resolve_xy_channels,
    to_gdal_vrt,
    to_geodataframe,
    to_geojson,
    to_gpkg,
)
from gdb_reader.reader import _grid_shift

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def source(tmp_path):
    return build_gdb(tmp_path / "synthetic.gdb")


@pytest.mark.parametrize("compression", [0, 1])
def test_binary_round_trip(tmp_path, compression):
    path = build_gdb(tmp_path / "synthetic.gdb", compression=compression)
    original = path.read_bytes()
    with open_gdb(path) as db:
        meta = db.get_metadata()
        assert db.header["compression_level"] == compression
        kinds = {block.kind for blocks in db._channel_data.values() for block in blocks.values()}
        assert kinds == ({200, 202} if compression else {200})
        assert any(oid >= db.header["undo_obj_base"] and block.top == 3
                   for oid, block in db._objects.items())
        assert [line["kind"] for line in db.list_lines()] == ["traverse", "tie", "traverse"]
        assert meta["line_selection"] == {"L10": True, "T20": False, "L30": True}
        x_symbol = next(ch["symbol"] for ch in meta["channels"] if ch["name"] == "X")
        assert meta["display_list"] == [{"name": "X", "symbol": x_symbol}]
        assert meta["creation_date"] == 45001.5
        assert meta["activity_log"] == "synthetic entry\r\n0\r\n"
        assert meta["ATLAS.GDB.LASTACCESSED"] == "2026/11/12  10:11:12"
        assert (meta["GRIDGEN_BLOB_X"], meta["GRIDGEN_BLOB_Y"]) == ("X", "Y")
        assert db.read_blob("Future metadata") == b"\xff\x00\xf0\x0f\x01"
        assert all(len(db.read_blob(name)) == blob["size"] for name, blob in meta["blobs"].items())
        assert isinstance(db.get_crs(), CrsInfo)
        assert db.get_crs() == meta["crs"]
        assert {pair["x_channel"]: pair.to_epsg() for pair in db.get_crs_pairs()} == {
            "X": 32610, "LONG": None,
        }
        assert {pair["x_channel"]: pair["authority"] for pair in db.get_crs_pairs()} == {
            "X": "EPSG", "LONG": None,
        }
        assert db.read_channel("L10", "X")[0] == 500000
        assert db.read_channel("L10", "Z").dtype == np.float32
        assert db.read_channel("L10", "LABEL").tolist() == ["alpha", "", "omega", "last"]
        for channel, dtype, offset, dummy in [
                ("I16", "u2", 2, 0x8001), ("I32", "u4", 2, 0x80000001),
                ("VECTOR", "u4", (0, 1), 0xF49DC5AE),
                ("X", "u8", 1, 0xC693B8B5B5056E17)]:
            assert db.read_channel("L10", channel, False).view(dtype)[offset] == dummy
            assert np.isnan(db.read_channel("L10", channel)[offset])
        np.testing.assert_array_equal(db.read_channel("L10", "REPEAT"), np.zeros(4))
        assert db.read_channel("L10", "VECTOR").shape == (4, 4)
        assert db.read_channel("L10", "SPARSE") is None
        assert db.read_line("L10", "SPARSE")["SPARSE"].isna().all()
        expanded = db.read_all(["I32", "VECTOR"], expand_arrays=True)
        assert expanded.shape == (12, 8)
        assert expanded["FIDUCIAL"].tolist() == [100.0, 100.25, 100.5, 100.75] * 3
    assert path.read_bytes() == original


@pytest.mark.parametrize(("offset", "bad"), [
    (0, 0), (4, 0), (12, 2), (16, 0),
    (32, 0), (36, 1), (44, 2), (48, 1), (32 + 32 + 560 + 16, 0),
])
def test_corrupt_ipj(tmp_path, offset, bad):
    payload = bytearray(ipj())
    payload[offset] = bad
    path = build_gdb(tmp_path / "invalid.gdb", primary_ipj=payload)
    with pytest.raises(GdbError):
        open_gdb(path)


def test_crs_serialization(tmp_path, source):
    pyproj = pytest.importorskip("pyproj")
    with open_gdb(source) as db:
        crs = db.get_crs()
        wkt = crs.to_wkt1()
        assert crs["datum"] == "WGS 84"
        assert 'PROJECTION["Transverse_Mercator"]' in wkt
        assert 'DATUM["WGS_1984"' in wkt
        assert 'AUTHORITY["EPSG","32610"]' in wkt and "TOWGS84" not in wkt
        assert crs.to_pyproj().to_epsg() == 32610
        assert "+proj=tmerc" in crs.to_proj4() and "+lon_0=-123.0" in crs.to_proj4()
        numeric = pyproj.CRS.from_proj4(crs.to_proj4())
        assert numeric.coordinate_operation.params[1].value == -123.0
        assert numeric.ellipsoid.inverse_flattening == pytest.approx(crs.to_pyproj().ellipsoid.inverse_flattening)
        _, _, nad = resolve_xy_channels(db, "LONG", "LAT")
        assert nad.to_epsg() is None
        assert 'DATUM["NAD27"' in nad.to_wkt1()
        assert "AUTHORITY" not in nad.to_wkt1()
        assert nad.to_pyproj().ellipsoid.semi_major_metre == 6378206.4
        assert nad.to_pyproj().ellipsoid.inverse_flattening == pytest.approx(
            1 / (1 - sqrt(1 - nad["e"] ** 2)))
        assert pyproj.CRS.from_proj4(nad.to_proj4()).is_geographic
    path = build_gdb(tmp_path / "reg_only.gdb", reg_only=True)
    with open_gdb(path) as db:
        fallback = db.get_crs()
        assert fallback.to_epsg() is None and fallback["method_id"] == 11
        assert fallback["lon_origin"] == -123 and fallback.to_pyproj().is_projected
    shifted = build_gdb(tmp_path / "shifted.gdb", primary_ipj=ipj(
        helmert=(1, 2, 3, pi / 648000, 0, 0, 1.000002)))
    with open_gdb(shifted) as db:
        crs = db.get_crs()
        assert crs.to_pyproj().is_bound
        params = crs.to_pyproj().coordinate_operation.params
        assert [p.value for p in params] == pytest.approx([1, 2, 3, 1, 0, 0, 2])
        assert pyproj.CRS.from_proj4(crs.to_proj4()).is_bound


def test_features(source):
    with open_gdb(source) as db:
        assert resolve_xy_channels(db)[:2] == ("X", "Y")
        assert resolve_xy_channels(db, "LONG", "LAT")[2]["datum"] == "NAD27"
        assert resolve_xy_channels(db, "LONG", "Y")[2] is None
        lines = list(iter_line_features(db, z_channel="Z"))
        assert [line["properties"]["line"] for line in lines] == ["L10", "T20"]
        assert lines[0]["geometry"] == {"type": "LineStringZ",
                                        "coordinates": [[500000, 5500000, 200], [500020, 5500020, 202]]}
        assert lines[0]["properties"] == {
            "line": "L10", "symbol": db.list_lines()[0]["symbol"], "number": 10, "line_type": 0,
            "kind": "traverse", "flight": 6, "date": 45000.5, "sample_count": 4, "valid_points": 2,
            "fid_start": 100, "fid_inc": 0.25,
        }
        points = list(iter_point_features(db, "L10", ["I16", "I32", "VECTOR", "LABEL", "SPARSE"]))
        assert points[0]["properties"] == {
            "LINE": "L10", "FIDUCIAL": 100, "I16": 22, "I32": 100000,
            "VECTOR": [1, None, 3, 4], "LABEL": "alpha", "SPARSE": None,
        }
        assert type(points[0]["properties"]["I16"]) is int
        assert points[1]["properties"]["I32"] is None
        assert points[1]["geometry"]["coordinates"] == [500020, 5500020]
        json.dumps(points, allow_nan=False)
        expanded = next(iter_point_features(db, "L10", "VECTOR", expand_arrays=True, z_channel="Z"))
        assert expanded["geometry"]["type"] == "PointZ"
        assert expanded["properties"]["VECTOR[1]"] is None


def test_all_dummy_line(tmp_path):
    path = build_gdb(tmp_path / "dummy.gdb", all_dummy=True)
    with open_gdb(path) as db:
        assert db.read_line("L30", "X")["X"].isna().all()
        assert list(iter_line_features(db, "L30")) == []
        assert list(iter_point_features(db, "L30")) == []


def test_fiducial_shifts_at_large_origins_and_small_increments():
    assert _grid_shift((1e12, 0.25, 4), (1e12 + 0.25, 0.25, 4)) == 1
    assert _grid_shift((1e12, 0.25, 4), (1e12 + 0.125, 0.25, 4)) is None
    assert _grid_shift((0, 1e-10, 4), (1e-10, 1e-10, 4)) == 1
    assert _grid_shift((0, 1e-10, 4), (0, 2e-10, 4)) is None


def test_non_ascii_structured_blob_is_rejected(tmp_path):
    path = build_gdb(tmp_path / "invalid.gdb", invalid_text="blob")
    with pytest.raises(UnsupportedGdbFeatureError, match="Non-ASCII text in activity log"):
        open_gdb(path)


@pytest.mark.parametrize(("suffix", "export"), [
    (".gpkg", to_gpkg), (".geojson", to_geojson), (".vrt", to_gdal_vrt),
])
def test_failed_export_does_not_leave_partial_output(tmp_path, suffix, export):
    path = build_gdb(tmp_path / "invalid.gdb", invalid_text="channel")
    output = tmp_path / ("output" + suffix)
    with open_gdb(path) as db, pytest.raises(UnsupportedGdbFeatureError, match="channel LABEL"):
        export(db, output, mode="points")
    assert not output.exists()
    assert not output.with_suffix(".csv").exists()


@pytest.mark.parametrize("shifted", [False, True])
def test_export_aligns_native_counts(tmp_path, shifted):
    path = build_gdb(tmp_path / "mixed.gdb", mixed_counts=True, primary_epsg=None, geo_epsg=4267,
                     shifted=shifted)
    with open_gdb(path) as db:
        assert db.get_crs().to_epsg() is None
        assert resolve_xy_channels(db, "LONG", "LAT")[2].to_epsg() == 4267
        with pytest.raises(UnsupportedGdbFeatureError, match="incompatible channel fiducial grids"):
            db.read_line("L10")
        assert db.read_channel("L10", "LABEL").tolist() == ["alpha"]
        assert db.read_channel("L10", "I32").size == 5
        assert next(iter_line_features(db, "L10"))["properties"]["sample_count"] == 4
        points = list(iter_point_features(db, "L10", ["LABEL", "I32"]))
        assert [p["properties"]["LABEL"] for p in points] == ([None, "alpha"] if shifted else ["alpha", None])
        assert [p["properties"]["I32"] for p in points] == ([0, -100000] if shifted else [100000, None])


def test_export_preserves_channels_named_like_standard_fields(tmp_path):
    path = build_gdb(tmp_path / "collision.gdb", collision=True)
    output = tmp_path / "collision.gpkg"
    with open_gdb(path) as db:
        point = next(iter_point_features(db, lines="L10"))
        assert point["properties"]["LINE"] == "L10"
        assert point["properties"]["FIDUCIAL"] == 100
        assert point["properties"]["_LINE"] == 1010
        assert point["properties"]["_fiducial"] == 1000
        to_gpkg(db, output, mode="points", lines="L10")
    with closing(sqlite3.connect(output)) as conn:
        assert conn.execute("SELECT LINE, FIDUCIAL, _LINE, _fiducial FROM points").fetchall() == [
            ("L10", 100.0, 1010, 1000), ("L10", 100.5, 1010, 1200),
        ]


@pytest.mark.parametrize("mode", ["lines", "points"])
@pytest.mark.parametrize("z", [None, "Z"], ids=["2D", "3D"])
def test_gpkg_real_gdal(tmp_path, source, mode, z):
    pyogrio = pytest.importorskip("pyogrio")
    pyproj = pytest.importorskip("pyproj")
    pytest.importorskip("geopandas")
    output = tmp_path / "survey.gpkg"
    with open_gdb(source) as db:
        crs = db.get_crs()
        to_gpkg(db, output, mode, layer="survey layer", channels=["I16", "VECTOR", "LABEL"],
                z_channel=z, expand_arrays=True)
    info = pyogrio.read_info(output)
    observed = pyogrio.read_dataframe(output)
    assert pyproj.CRS.from_user_input(info["crs"]).to_epsg() == 32610
    assert observed.crs.to_epsg() == 32610
    kind = "LineString" if mode == "lines" else "Point"
    assert info["geometry_type"] == kind + (" Z" if z else "")
    assert info["total_bounds"] == (500000, 5500000, 500120, 5500020)
    assert tuple(observed.total_bounds) == info["total_bounds"]
    assert len(observed) == info["features"] == (2 if mode == "lines" else 6)
    assert observed.geometry.has_z.all() == bool(z)
    coords = (500000, 5500000, 200) if z else (500000, 5500000)
    assert tuple(observed.geometry.iloc[0].coords[0]) == coords
    if mode == "lines":
        assert observed["line"].tolist() == ["L10", "T20"]
        assert observed["valid_points"].tolist() == [2, 3]
    else:
        assert observed["LINE"].tolist() == ["L10", "L10", "T20", "T20", "T20", "L30"]
        assert observed.iloc[0]["FIDUCIAL"] == 100 and observed.iloc[0]["LABEL"] == "alpha"
        assert observed.iloc[0]["I16"] == 22 and np.isnan(observed.iloc[1]["I16"])
        assert np.isnan(observed.iloc[0]["VECTOR[1]"])
    with closing(sqlite3.connect(output)) as conn:
        assert conn.execute("PRAGMA application_id").fetchone()[0] == 0x47504B47
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 10200
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT definition FROM gpkg_spatial_ref_sys WHERE srs_id=32610").fetchone()[0] == crs.to_wkt1()
        assert conn.execute("SELECT z FROM gpkg_geometry_columns").fetchone()[0] == int(bool(z))


@pytest.mark.parametrize("mode", ["lines", "points"])
@pytest.mark.parametrize("z", [None, "Z"], ids=["2D", "3D"])
def test_vrt_real_gdal(tmp_path, source, mode, z):
    pyogrio = pytest.importorskip("pyogrio")
    pytest.importorskip("geopandas")
    output = tmp_path / "survey & data.vrt"
    with open_gdb(source) as db:
        to_gdal_vrt(db, output, mode, channels=["X", "LABEL", "VECTOR"], z_channel=z)
        assert ElementTree.parse(output).findtext(".//LayerSRS") == db.get_crs().to_wkt1()
    with output.with_suffix(".csv").open(newline="", encoding="utf-8") as companion:
        header = next(csv.reader(companion))
        assert header[:1 if mode == "lines" else 2] == (["WKT"] if mode == "lines" else ["X", "Y"])
    observed = pyogrio.read_dataframe(output)
    assert observed.crs.to_epsg() == 32610
    assert len(observed) == (2 if mode == "lines" else 6)
    assert observed.geometry.has_z.all() == bool(z)
    assert observed.geometry.iloc[0].coords[0][:2] == (500000, 5500000)
    if mode == "points":
        assert observed.iloc[0]["X"] == 500000
        assert observed.iloc[0]["LABEL"] == "alpha"
        assert json.loads(observed.iloc[0]["VECTOR"]) == [1, None, 3, 4]


def test_vrt_nulls_and_numeric_field_names(tmp_path, source):
    pyogrio = pytest.importorskip("pyogrio")
    pytest.importorskip("geopandas")
    output = tmp_path / "numeric-header.vrt"
    with open_gdb(source) as db:
        # The source layout can contain a purely numeric channel name.
        db._channels["123"] = db._channels.pop("I16") | {"name": "123"}
        for blocks in db._channel_data.values():
            blocks["123"] = blocks.pop("I16")
        to_gdal_vrt(db, output, "points", channels=["123", "SPARSE"])
    observed = pyogrio.read_dataframe(output)
    assert observed.iloc[0]["123"] == 22
    assert np.isnan(observed.iloc[1]["123"])
    assert np.isnan(observed.iloc[0]["SPARSE"])


def test_custom_and_unknown_srs(tmp_path, source):
    pyogrio = pytest.importorskip("pyogrio")
    pyproj = pytest.importorskip("pyproj")
    pytest.importorskip("geopandas")
    output = tmp_path / "native.gpkg"
    with open_gdb(source) as db:
        _, _, crs = resolve_xy_channels(db, "LONG", "LAT")
        to_gpkg(db, output, x_channel="LONG", y_channel="LAT")
        with closing(sqlite3.connect(output)) as conn:
            assert conn.execute("SELECT srs_id FROM gpkg_contents").fetchone() == (100001,)
            assert conn.execute("SELECT definition FROM gpkg_spatial_ref_sys WHERE srs_id=100001").fetchone() == (crs.to_wkt1(),)
    info = pyogrio.read_info(output)
    assert pyproj.CRS.from_user_input(info["crs"]).ellipsoid.semi_major_metre == 6378206.4
    undeclared = build_gdb(tmp_path / "undeclared.gdb", with_crs=False)
    with open_gdb(undeclared) as db:
        assert resolve_xy_channels(db, "X", "Y") == ("X", "Y", None)
        with pytest.raises(ValueError, match="ambiguous or missing"):
            resolve_xy_channels(db)
        to_gpkg(db, tmp_path / "unknown.gpkg", x_channel="X", y_channel="Y")
    unknown = pyogrio.read_info(tmp_path / "unknown.gpkg")["crs"]
    assert unknown is None or pyproj.CRS.from_user_input(unknown).is_engineering


def test_geojson_and_geodataframe(tmp_path, source):
    path = tmp_path / "native.geojson"
    with open_gdb(source) as db:
        to_geojson(db, path, "points", channels=["VECTOR"], z_channel="Z")
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["type"] == "FeatureCollection"
        assert data["crs_name"] == "EPSG:32610" and data["crs_wkt"] == db.get_crs().to_wkt1()
        assert len(data["features"]) == 6
        assert data["features"][0]["geometry"] == {"type": "Point", "coordinates": [500000, 5500000, 200]}
        assert data["features"][0]["properties"]["VECTOR"] == [1, None, 3, 4]
        pytest.importorskip("geopandas")
        for mode, count in [("lines", 2), ("points", 6)]:
            frame = to_geodataframe(db, mode, channels=["I32"], z_channel="Z")
            assert len(frame) == count
            assert frame.crs.equals(db.get_crs().to_pyproj())
            assert frame.geometry.has_z.all()
        assert to_geodataframe(db, lines=[]).empty


def cli(*args):
    return subprocess.run([sys.executable, "-B", "-m", "gdb_reader", *map(str, args)],
                          cwd=ROOT, text=True, capture_output=True, check=False)


def test_cli(tmp_path, source):
    for args, expected in [
            (("info", source), "3 lines"),
            (("info", source, "--json"), "32610"),
            (("lines", source), "T20"),
            (("channels", source), "VECTOR")]:
        result = cli(*args)
        assert result.returncode == 0, result.stderr
        assert expected in result.stdout
        if "--json" in args:
            assert json.loads(result.stdout)["crs"]["epsg"] == 32610
    for suffix in ("gpkg", "geojson", "vrt", "csv"):
        output = tmp_path / f"cli_{suffix}.{suffix}"
        options = [] if suffix == "csv" else ["--layer", "custom"]
        result = cli("export", source, output, "--mode", "points", "--lines", "L10",
                     "--channels", "Z", "VECTOR", "--x", "X", "--y", "Y", "--z", "Z",
                     "--expand-arrays", *options)
        assert result.returncode == 0, result.stderr
        assert output.is_file()
    with (tmp_path / "cli_csv.csv").open(newline="", encoding="utf-8") as out:
        rows = list(csv.DictReader(out))
        assert len(rows) == 2 and float(rows[0]["X"]) == 500000 and rows[0]["VECTOR[1]"] == ""
    for args, code, message in [
        (("export", source, source), 2, "output extension"),
        (("export", source, tmp_path / "out.csv", "--channels", "X"), 2, "--mode points"),
        (("export", source, tmp_path / "cli_csv.csv"), 1, "cli_csv.csv"),
        (("export", source, tmp_path / "bad.csv", "--z", "missing"), 1, "Unknown coordinate"),
        (("info", tmp_path / "missing.gdb"), 1, "missing.gdb"),
    ]:
        result = cli(*args)
        assert result.returncode == code and message in result.stderr
        assert "Traceback" not in result.stderr

