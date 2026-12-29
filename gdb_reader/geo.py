"""Native-coordinate GIS features and exports for a read-only GDB database."""

import csv
import json
import sqlite3
from contextlib import closing, contextmanager
from math import isfinite
from pathlib import Path
from struct import pack
from xml.etree import ElementTree as ET

import numpy as np

from .crs import CrsInfo

_LINE_FIELDS = {
    "line": "TEXT", "symbol": "INTEGER", "number": "INTEGER", "line_type": "INTEGER",
    "kind": "TEXT", "flight": "INTEGER", "date": "REAL", "sample_count": "INTEGER",
    "valid_points": "INTEGER", "fid_start": "REAL", "fid_inc": "REAL",
}
_WGS84 = ('GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563]],'
          'PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433],AUTHORITY["EPSG","4326"]]')
_GPKG_SCHEMA = """
CREATE TABLE gpkg_spatial_ref_sys (
  srs_name TEXT NOT NULL, srs_id INTEGER NOT NULL PRIMARY KEY,
  organization TEXT NOT NULL, organization_coordsys_id INTEGER NOT NULL,
  definition TEXT NOT NULL, description TEXT
);
CREATE TABLE gpkg_contents (
  table_name TEXT NOT NULL PRIMARY KEY, data_type TEXT NOT NULL, identifier TEXT UNIQUE,
  description TEXT DEFAULT '',
  last_change DATETIME NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  min_x DOUBLE, min_y DOUBLE, max_x DOUBLE, max_y DOUBLE, srs_id INTEGER,
  FOREIGN KEY (srs_id) REFERENCES gpkg_spatial_ref_sys(srs_id)
);
CREATE TABLE gpkg_geometry_columns (
  table_name TEXT NOT NULL, column_name TEXT NOT NULL, geometry_type_name TEXT NOT NULL,
  srs_id INTEGER NOT NULL, z TINYINT NOT NULL, m TINYINT NOT NULL,
  PRIMARY KEY (table_name, column_name), UNIQUE (table_name),
  FOREIGN KEY (table_name) REFERENCES gpkg_contents(table_name),
  FOREIGN KEY (srs_id) REFERENCES gpkg_spatial_ref_sys(srs_id)
);
"""


def _check_axis(catalog, name):
    if name not in catalog:
        raise KeyError(f"Unknown coordinate channel {name!r}")
    item = catalog[name]
    if item["dtype"] < 0 or item["array"] != 1:
        raise ValueError(f"Coordinate channel {name!r} must be scalar and numeric")


class _CoordinatePairError(ValueError):
    """The catalog has no unambiguous default coordinate pair."""


def resolve_xy_channels(db, x_channel=None, y_channel=None) -> tuple[str, str, CrsInfo | None]:
    """Resolve the native coordinate channels and look up their exact declared CRS."""
    catalog = {item["name"]: item for item in db.list_channels()}
    primary = db.get_crs() or {}
    pairs = db.get_crs_pairs()
    x = primary.get("x_channel") if x_channel is None else x_channel
    y = primary.get("y_channel") if y_channel is None else y_channel
    if x is None or y is None:
        matching = [(p["x_channel"], p["y_channel"]) for p in pairs
                    if (x is None or p["x_channel"] == x) and (y is None or p["y_channel"] == y)
                    and p["x_channel"] in catalog and p["y_channel"] in catalog]
        if len(matching) == 1:
            x, y = matching[0]
    if x is None or y is None:
        raise _CoordinatePairError("Coordinate pair is ambiguous or missing. Specify x_channel and y_channel.")
    if x == y:
        raise ValueError("X and Y must be distinct channels")
    for name in (x, y):
        _check_axis(catalog, name)
    crs = next((p for p in pairs if (p["x_channel"], p["y_channel"]) == (x, y)
                and p.get("method_id") in (1, 11)), None)
    return x, y, crs


def _json_value(value):
    if isinstance(value, np.ndarray):
        return [_json_value(item) for item in value]
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not isfinite(value):
        return None
    if isinstance(value, str) and not value:
        return None
    return value


def _feature_rows(db, mode, lines, channels, x_channel, y_channel, z_channel, expand_arrays):
    if mode not in ("lines", "points"):
        raise ValueError("mode must be 'lines' or 'points'")
    x, y, crs = resolve_xy_channels(db, x_channel, y_channel)
    axes = [x, y]
    if z_channel is not None:
        _check_axis({item["name"]: item for item in db.list_channels()}, z_channel)
        axes.append(z_channel)
    line_catalog = {item["name"]: item for item in db.list_lines()}
    names = list(line_catalog) if lines is None else ([lines] if isinstance(lines, str) else list(lines))
    for name in names:
        if name not in line_catalog:
            raise KeyError(f"Unknown line {name!r}")

    selected = db._selection(channels, allow_frame_names=True) if mode == "points" else []
    columns = db._output_columns(list(dict.fromkeys([*selected, *axes])), expand_arrays,
                                 disambiguate=True)
    if mode == "points":
        catalog = {item["name"]: item for item in db.list_channels()}
        fields = {"LINE": "TEXT", "FIDUCIAL": "REAL"}
        for name in selected:
            output = columns[name]
            item = catalog[name]
            storage = ("TEXT" if item["dtype"] < 0 or (item["array"] > 1 and len(output) == 1)
                       else "INTEGER" if item["dtype"] in (2, 3) else "REAL")
            fields.update(dict.fromkeys(output, storage))
    else:
        fields = dict(_LINE_FIELDS)

    xy_columns = [columns[axis][0] for axis in axes]
    dimensions = "Z" if z_channel is not None else ""
    geometry_type = ("Point" if mode == "points" else "LineString") + dimensions

    def features():
        for name in names:
            blocks = db._channel_data.get(name, {})
            if any(axis not in blocks for axis in axes):
                continue
            grid = blocks[x].grid
            frame = db._read_line(name, columns, True, xy_grid=grid)
            coords = frame[xy_columns].to_numpy(dtype=float)
            indices = np.flatnonzero(np.isfinite(coords).all(axis=1))
            if mode == "lines":
                if len(indices) < 2:
                    continue
                item = line_catalog[name]
                attrs = {
                    "line": name, "symbol": item["symbol"], "number": item["number"],
                    "line_type": item["type"], "kind": item["kind"], "flight": item["flight"],
                    "date": _json_value(item["date"]), "sample_count": len(frame),
                    "valid_points": len(indices), "fid_start": grid[0], "fid_inc": grid[1],
                }
                yield _feature(geometry_type, coords[indices].tolist(), attrs)
            else:
                rows = frame.iloc[indices][list(fields)].itertuples(index=False, name=None)
                for index, row in zip(indices, rows):
                    attrs = {key: _json_value(value) for key, value in zip(fields, row)}
                    for key, value in attrs.items():
                        if value is not None and fields[key] == "INTEGER":
                            attrs[key] = int(value)
                    yield _feature(geometry_type, coords[index].tolist(), attrs)

    return crs, fields, geometry_type, features()


def _feature(geometry_type, coords, attrs):
    return {"type": "Feature", "geometry": {"type": geometry_type, "coordinates": coords},
            "properties": attrs}


def iter_line_features(db, lines=None, x_channel=None, y_channel=None, z_channel=None):
    """Yield line features with at least two finite positions."""
    yield from _feature_rows(db, "lines", lines, None, x_channel, y_channel, z_channel, False)[3]


def iter_point_features(db, lines=None, channels=None, x_channel=None, y_channel=None,
                        z_channel=None, expand_arrays=False):
    """Yield one feature for each finite sample, preserving line and fiducial."""
    yield from _feature_rows(db, "points", lines, channels, x_channel, y_channel, z_channel,
                             expand_arrays)[3]


def _sql_name(name):
    if not name or "\x00" in name:
        raise ValueError("Invalid SQLite identifier")
    return '"' + name.replace('"', '""') + '"'


def _value(value):
    return json.dumps(value, allow_nan=False, separators=(",", ":")) if isinstance(value, list) else value


@contextmanager
def _new_output(path):
    """Reserve an output exclusively and remove it if its writer fails."""
    handle = path.open("xb")
    try:
        handle.close()
        yield
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def _unique_name(name, used):
    while name.casefold() in used:
        name = "_" + name
    used.add(name.casefold())
    return name


def _gp_geometry(feature, srs_id, points, z):
    coords = feature["geometry"]["coordinates"]
    coords = [coords] if points else coords
    envelope = [value for axis in zip(*coords) for value in (min(axis), max(axis))]
    flags = 5 if z else 3
    header = pack(f"<2sBBi{len(envelope)}d", b"GP", 0, flags, srs_id, *envelope)
    wkb = pack("<BI", 1, (1 if points else 2) + (1000 if z else 0))
    if not points:
        wkb += pack("<I", len(coords))
    position = "<3d" if z else "<2d"
    return header + wkb + b"".join(pack(position, *coord) for coord in coords), envelope


def _gp_srs(crs):
    rows = {
        -1: ("Undefined Cartesian SRS", -1, "NONE", -1, "undefined", "undefined Cartesian CRS"),
        0: ("Undefined geographic SRS", 0, "NONE", 0, "undefined", "undefined geographic CRS"),
        4326: ("WGS 84", 4326, "EPSG", 4326, _WGS84, "WGS 84 longitude/latitude"),
    }
    srs_id = -1
    if crs is not None:
        epsg = crs.to_epsg()
        srs_id = epsg if epsg is not None else 100001
        rows[srs_id] = (crs.get("name") or "Native GDB CRS", srs_id,
                        "EPSG" if epsg is not None else "NONE", srs_id, crs.to_wkt1(), "")
    return srs_id, rows.values()


def to_gpkg(db, path, mode="lines", layer=None, lines=None, channels=None, x_channel=None,
            y_channel=None, z_channel=None, expand_arrays=False):
    """Create a GeoPackage 1.2 with one layer and its native CRS."""
    crs, fields, _, features = _feature_rows(
        db, mode, lines, channels, x_channel, y_channel, z_channel, expand_arrays)
    layer = mode if layer is None else layer
    name = _sql_name(layer)
    if layer.casefold().startswith(("gpkg_", "sqlite_")):
        raise ValueError(f"Reserved GeoPackage layer name {layer!r}")
    used = {field.casefold() for field in fields}
    if len(used) != len(fields):
        raise ValueError("GeoPackage field names must be unique ignoring case")
    id_name = _sql_name(_unique_name("fid", used))
    geom_name = _unique_name("geom", used)
    geom = _sql_name(geom_name)
    attributes = "".join(f", {_sql_name(key)} {value}" for key, value in fields.items())
    columns = ", ".join([geom, *map(_sql_name, fields)])
    binds = ", ".join("?" for _ in range(1 + len(fields)))
    insert = f"INSERT INTO {name} ({columns}) VALUES ({binds})"
    srs_id, srs_rows = _gp_srs(crs)
    points, z = mode == "points", z_channel is not None
    geometry_name = "POINT" if points else "LINESTRING"
    path = Path(path)
    with _new_output(path), closing(sqlite3.connect(path)) as out:
        out.execute("PRAGMA foreign_keys = ON")
        out.executescript("BEGIN;\nPRAGMA application_id = 1196444487;\n"
                          "PRAGMA user_version = 10200;\n" + _GPKG_SCHEMA)
        with out:
            out.executemany("INSERT INTO gpkg_spatial_ref_sys VALUES (?,?,?,?,?,?)", srs_rows)
            out.execute(f"CREATE TABLE {name} ({id_name} INTEGER PRIMARY KEY AUTOINCREMENT, "
                        f"{geom} {geometry_name} NOT NULL{attributes})")
            out.execute("INSERT INTO gpkg_contents (table_name,data_type,identifier,srs_id) "
                        "VALUES (?,'features',?,?)", (layer, layer, srs_id))
            out.execute("INSERT INTO gpkg_geometry_columns VALUES (?,?,?,?,?,0)",
                        (layer, geom_name, geometry_name, srs_id, int(z)))
            bounds = None

            def records():
                nonlocal bounds
                for feature in features:
                    blob, (min_x, max_x, min_y, max_y, *_) = _gp_geometry(feature, srs_id, points, z)
                    if bounds is None:
                        bounds = (min_x, min_y, max_x, max_y)
                    else:
                        bounds = (min(bounds[0], min_x), min(bounds[1], min_y),
                                  max(bounds[2], max_x), max(bounds[3], max_y))
                    yield blob, *(_value(feature["properties"][key]) for key in fields)

            out.executemany(insert, records())
            if bounds is not None:
                out.execute("UPDATE gpkg_contents SET min_x=?,min_y=?,max_x=?,max_y=? "
                            "WHERE table_name=?", (*bounds, layer))
    return path


def to_geojson(db, path, mode="lines", layer=None, lines=None, channels=None, x_channel=None,
               y_channel=None, z_channel=None, expand_arrays=False):
    """Write a FeatureCollection in the database CRS with foreign CRS metadata."""
    crs, _, _, features = _feature_rows(
        db, mode, lines, channels, x_channel, y_channel, z_channel, expand_arrays)
    header = {"type": "FeatureCollection"}
    if layer is not None:
        header["name"] = layer
    if crs is not None:
        header.update(crs_name=crs.get("identifier") or crs.get("name"), crs_wkt=crs.to_wkt1())
    path = Path(path)
    with _new_output(path), path.open("w", encoding="utf-8") as out:
        out.write(json.dumps(header, allow_nan=False)[:-1] + ',"features":[\n')
        separator = ""
        for feature in features:
            feature["geometry"]["type"] = feature["geometry"]["type"].removesuffix("Z")
            out.write(separator + json.dumps(feature, allow_nan=False))
            separator = ",\n"
        out.write("\n]}\n")
    return path


def _csv_layout(mode, z, fields):
    geometry = ["WKT"] if mode == "lines" else (["X", "Y", "Z"] if z else ["X", "Y"])
    used = {name.casefold() for name in geometry}
    attributes = [_unique_name(name, used) for name in fields]
    return geometry, attributes


def _write_csv(path, mode, z, fields, features, csv_layout):
    geometry, attributes = csv_layout
    with path.open("w", encoding="utf-8", newline="") as out:
        writer = csv.writer(out)
        writer.writerow([*geometry, *attributes])
        for feature in features:
            coords = feature["geometry"]["coordinates"]
            if mode == "lines":
                vertices = ", ".join(" ".join(map(str, position)) for position in coords)
                coords = [f'LINESTRING{" Z" if z else ""} ({vertices})']
            writer.writerow([*coords, *(_value(feature["properties"][key]) for key in fields)])


def to_csv(db, path, mode="lines", lines=None, channels=None, x_channel=None,
           y_channel=None, z_channel=None, expand_arrays=False):
    """Write CSV with WKT for lines or native coordinate columns for points."""
    _, fields, _, features = _feature_rows(
        db, mode, lines, channels, x_channel, y_channel, z_channel, expand_arrays)
    path = Path(path)
    z = z_channel is not None
    with _new_output(path):
        _write_csv(path, mode, z, fields, features, _csv_layout(mode, z, fields))
    return path


def to_gdal_vrt(db, vrt_path, mode="lines", layer=None, lines=None, channels=None, x_channel=None,
                y_channel=None, z_channel=None, expand_arrays=False):
    """Write an OGR VRT and its companion CSV in the same directory."""
    crs, fields, geometry_type, features = _feature_rows(
        db, mode, lines, channels, x_channel, y_channel, z_channel, expand_arrays)
    path = Path(vrt_path)
    csv_path = path.with_suffix(".csv")
    if path == csv_path or path.exists() or csv_path.exists():
        raise FileExistsError(f"VRT and companion CSV require distinct new paths: {path}, {csv_path}")
    z = z_channel is not None
    layout = _csv_layout(mode, z, fields)
    root = ET.Element("OGRVRTDataSource")
    item = ET.SubElement(root, "OGRVRTLayer", name=layer or mode)
    ET.SubElement(item, "SrcDataSource", relativeToVRT="1", shared="0").text = csv_path.name
    ET.SubElement(item, "SrcLayer").text = csv_path.stem
    options = ET.SubElement(item, "OpenOptions")
    ET.SubElement(options, "OOI", key="EMPTY_STRING_AS_NULL").text = "YES"
    ET.SubElement(options, "OOI", key="HEADERS").text = "YES"
    ET.SubElement(item, "GeometryType").text = "wkb" + geometry_type.removesuffix("Z") + ("25D" if z else "")
    if crs is not None:
        ET.SubElement(item, "LayerSRS").text = crs.to_wkt1()
    if mode == "lines":
        ET.SubElement(item, "GeometryField", encoding="WKT", field="WKT")
    else:
        axes = {"x": "X", "y": "Y"}
        if z:
            axes["z"] = "Z"
        ET.SubElement(item, "GeometryField", encoding="PointFromColumns", **axes)
    types = {"TEXT": "String", "INTEGER": "Integer64", "REAL": "Real"}
    for (key, storage), source in zip(fields.items(), layout[1]):
        ET.SubElement(item, "Field", name=key, src=source, type=types[storage])
    ET.indent(root)
    xml = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    try:
        ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ValueError("VRT metadata contains characters invalid in XML") from exc
    with _new_output(csv_path), _new_output(path):
        _write_csv(csv_path, mode, z, fields, features, layout)
        path.write_bytes(xml)
    return path


def to_geodataframe(db, mode="lines", lines=None, channels=None, x_channel=None, y_channel=None,
                    z_channel=None, expand_arrays=False):
    """Create a GeoDataFrame using optional GeoPandas, Shapely and pyproj."""
    import geopandas as gpd
    from pandas import DataFrame
    from shapely.geometry import LineString, Point

    crs, fields, _, features = _feature_rows(
        db, mode, lines, channels, x_channel, y_channel, z_channel, expand_arrays)
    geometry = Point if mode == "points" else LineString
    attrs, shapes = [], []
    for feature in features:
        attrs.append(feature["properties"])
        shapes.append(geometry(feature["geometry"]["coordinates"]))
    frame = DataFrame(attrs, columns=list(fields))
    geom_name = _unique_name("geometry", {key.casefold() for key in fields})
    frame[geom_name] = gpd.GeoSeries(shapes, crs=crs.to_pyproj() if crs is not None else None)
    return gpd.GeoDataFrame(frame, geometry=geom_name)

