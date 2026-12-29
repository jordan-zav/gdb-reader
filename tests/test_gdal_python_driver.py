"""Unit tests for the GDAL/OGR RFC 76 Python driver (ogr_GeosoftGDB.py)."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

from synthetic_gdb import build_gdb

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
    assert drv.identify(str(other_path), b"", 0) is False
    assert drv.identify(str(folder), b"", 0) is False
    assert drv.open(str(other_path), b"", 0, {}) is None


def test_driver_layers_features_and_open_options(tmp_path, monkeypatch):
    mod = _load_driver_module(monkeypatch)
    drv = mod.Driver()
    gdb_path = build_gdb(tmp_path / "survey.gdb", compression=1)

    ds = drv.open(str(gdb_path), b"!CBD", 0, {"Z_CHANNEL": "Z", "EXPAND_ARRAYS": "YES"})
    try:
        assert [layer.name for layer in ds.layers] == ["lines", "points"]
        lines_layer, points_layer = ds.layers

        assert lines_layer.geometry_fields[0]["type"] == "LineStringZ"
        assert "EPSG" in lines_layer.geometry_fields[0]["srs"]
        line_features = list(lines_layer)
        assert len(line_features) == 2
        assert line_features[0]["geometry_fields"]["geom"].startswith("LINESTRING Z (")
        assert line_features[0]["fields"]["line"] == "L10"

        point_field_names = [f["name"] for f in points_layer.fields]
        assert "VECTOR_0" in point_field_names
        assert "VECTOR_3" in point_field_names
        assert points_layer.geometry_fields[0]["type"] == "PointZ"
        point_features = list(points_layer)
        assert len(point_features) == 6
        assert point_features[0]["geometry_fields"]["geom"].startswith("POINT Z (")
    finally:
        ds.close()
