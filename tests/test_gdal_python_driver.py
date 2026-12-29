"""Unit tests for the GDAL/OGR RFC 76 Python driver (ogr_GeosoftGDB.py)."""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest
from synthetic_gdb import build_gdb

from gdb_reader import open_gdb

DRIVER_PATH = Path(__file__).resolve().parents[1] / "gdal_driver" / "ogr_GeosoftGDB.py"


def _load_driver_module(monkeypatch):
    stub = types.ModuleType("gdal_python_driver")

    class BaseDriver:
        pass

    class BaseDataset:
        pass

    class BaseLayer:
        pass

    stub.BaseDriver = BaseDriver
    stub.BaseDataset = BaseDataset
    stub.BaseLayer = BaseLayer
    monkeypatch.setitem(sys.modules, "gdal_python_driver", stub)

    spec = importlib.util.spec_from_file_location("ogr_GeosoftGDB", DRIVER_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_driver_metadata_and_identify(tmp_path, monkeypatch):
    text = DRIVER_PATH.read_text(encoding="utf-8")
    assert '# gdal: DRIVER_NAME = "GeosoftGDB"' in text
    assert "# gdal: DRIVER_SUPPORTED_API_VERSION = [1]" in text
    assert '# gdal: DRIVER_DCAP_VECTOR = "YES"' in text

    mod = _load_driver_module(monkeypatch)
    drv = mod.Driver()

    gdb_path = build_gdb(tmp_path / "sample.gdb", compression=1)
    other_path = tmp_path / "other.gdb"
    other_path.write_bytes(b"NOT_CBD_FILE")
    folder = tmp_path / "esri_like.gdb"
    folder.mkdir()

    assert drv.identify(str(gdb_path), b"!CBD\x00\x00\x00\x00", 0) is True
    assert drv.identify(str(gdb_path), b"", 0) is True
    assert drv.identify(str(gdb_path), b"!C", 0) is True
    assert drv.identify(str(other_path), b"", 0) is False
    assert drv.identify(str(folder), b"", 0) is False
    assert drv.open(str(other_path), b"", 0, {}) is None
    assert drv.open(str(gdb_path), b"!CBD", 1, {}) is None


def test_driver_layers_features_and_open_options(tmp_path, monkeypatch):
    mod = _load_driver_module(monkeypatch)
    drv = mod.Driver()
    gdb_path = build_gdb(tmp_path / "survey.gdb", compression=1)

    ds = drv.open(str(gdb_path), b"!CBD", 0, {"Z_CHANNEL": "Z", "EXPAND_ARRAYS": "YES"})
    try:
        assert [layer.name for layer in ds.layers] == ["lines", "points"]
        lines_layer, points_layer = ds.layers

        assert lines_layer.geometry_fields[0]["type"] == "LineStringZ"
        with open_gdb(gdb_path) as db:
            assert lines_layer.geometry_fields[0]["srs"] == db.get_crs().to_wkt1()
        line_field_names = [f["name"] for f in lines_layer.fields]
        line_features = list(lines_layer)
        assert len(line_features) == 2
        assert set(line_field_names) == set(line_features[0]["fields"].keys())
        assert line_features[0]["geometry_fields"]["geom"].startswith("LINESTRING Z (")
        assert line_features[0]["fields"]["line"] == "L10"

        point_field_names = [f["name"] for f in points_layer.fields]
        assert "VECTOR[0]" in point_field_names
        assert "VECTOR[3]" in point_field_names
        assert points_layer.geometry_fields[0]["type"] == "PointZ"
        point_features = list(points_layer)
        assert len(point_features) == 6
        assert set(point_field_names) == set(point_features[0]["fields"].keys())
        assert point_features[0]["fields"]["VECTOR[0]"] == 1.0
        assert point_features[0]["fields"]["VECTOR[1]"] is None
        assert point_features[0]["geometry_fields"]["geom"].startswith("POINT Z (")
    finally:
        ds.close()


def test_driver_non_spatial_fallback_without_crs(tmp_path, monkeypatch):
    mod = _load_driver_module(monkeypatch)
    drv = mod.Driver()
    gdb_path = build_gdb(tmp_path / "nocrs.gdb", compression=1, with_crs=False)

    ds = drv.open(str(gdb_path), b"!CBD", 0, {})
    try:
        assert [layer.name for layer in ds.layers] == ["points"]
        points_layer = ds.layers[0]
        assert points_layer.geometry_fields == []
        point_field_names = [f["name"] for f in points_layer.fields]
        feats = list(points_layer)
        assert len(feats) == 12
        assert set(point_field_names) == set(feats[0]["fields"].keys())
        assert feats[0]["geometry_fields"] == {}
        assert feats[0]["fields"]["I16"] == 22
        assert type(feats[0]["fields"]["I16"]) is int
        assert json.loads(feats[0]["fields"]["VECTOR"]) == [1, None, 3, 4]
        assert feats[1]["fields"]["LABEL"] is None
    finally:
        ds.close()


def test_driver_non_spatial_union_and_collisions(tmp_path, monkeypatch):
    mod = _load_driver_module(monkeypatch)
    path = build_gdb(tmp_path / "table.gdb", with_crs=False, mixed_counts=True, shifted=True,
                     collision=True)
    ds = mod.Driver().open(str(path), open_options={"expand_arrays": "yes"})
    try:
        layer = ds.layers[0]
        rows = [feature["fields"] for feature in layer if feature["fields"]["LINE"] == "L10"]
        assert [row["FIDUCIAL"] for row in rows] == [99.75, 100, 100.25, 100.5, 100.75]
        assert rows[0]["I32"] == 100000
        assert rows[1]["VECTOR[0]"] == 1 and rows[1]["VECTOR[1]"] is None
        assert rows[3]["LABEL"] == "alpha"
        assert rows[1]["_LINE"] == 1010 and rows[1]["_fiducial"] == 1000
    finally:
        db = ds._db
        ds.close()
        ds.close()
    with pytest.raises(ValueError, match="closed"):
        db.list_lines()


@pytest.mark.parametrize(("options", "error", "message"), [
    ({"Z_CHANNEL": "unknown"}, KeyError, "Unknown coordinate channel"),
    ({"Z_CHANNEL": "VECTOR"}, ValueError, "scalar and numeric"),
    ({"EXPAND_ARRAYS": "maybe"}, ValueError, "boolean"),
])
def test_driver_closes_database_on_invalid_options(tmp_path, monkeypatch, options, error, message):
    mod = _load_driver_module(monkeypatch)
    path = build_gdb(tmp_path / "spatial.gdb")
    with open_gdb(path) as db:
        monkeypatch.setattr(mod, "open_gdb", lambda _: db)
        with pytest.raises(error, match=message):
            mod.Driver().open(str(path), open_options=options)
        with pytest.raises(ValueError, match="closed"):
            db.list_lines()
