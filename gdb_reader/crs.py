"""Coordinate reference systems decoded from the database, in native units."""

from math import isfinite, pi, sqrt

from .exceptions import UnsupportedGdbFeatureError

_TM_PARAMETERS = (
    ("latitude_of_origin", "lat_origin", "lat_0"),
    ("central_meridian", "lon_origin", "lon_0"),
    ("scale_factor", "scale_factor", "k"),
    ("false_easting", "false_easting", "x_0"),
    ("false_northing", "false_northing", "y_0"),
)


def _quote(value):
    return '"' + value.replace('"', '""') + '"'


class CrsInfo(dict):
    """Decoded CRS with the same mapping keys returned by earlier readers."""

    def to_epsg(self) -> int | None:
        """Return the explicit EPSG code, if present in the IPJ."""
        return self.get("epsg")

    def _definition(self):
        method = self.get("method_id")
        if method not in (1, 11):
            raise UnsupportedGdbFeatureError("No supported CRS definition for this coordinate pair")
        a, e, meridian, unit_scale = (self.get(key) for key in
                                      ("a", "e", "prime_meridian", "unit_scale"))
        if (any(value is None or not isfinite(value) for value in (a, e, meridian, unit_scale))
                or a <= 0 or not 0 <= e < 1 or unit_scale <= 0 or not self.get("ellipsoid")):
            raise UnsupportedGdbFeatureError("Incomplete or invalid CRS ellipsoid or unit parameters")
        # Rationalize 1 / (1 - sqrt(1 - e²)) to avoid subtraction near zero.
        squared = e * e
        rf = (1 + sqrt(1 - squared)) / squared if squared else 0.0
        if not isfinite(rf):
            raise UnsupportedGdbFeatureError("CRS inverse flattening is outside the supported range")
        params = [self.get(key) for _, key, _ in _TM_PARAMETERS] if method == 11 else []
        if any(value is None or not isfinite(value) for value in params):
            raise UnsupportedGdbFeatureError("Incomplete Transverse Mercator parameters")
        if params and params[2] <= 0:
            raise UnsupportedGdbFeatureError("Transverse Mercator scale must be positive")
        return method, rf, params

    def _towgs84(self):
        values = self.get("helmert_7param")
        if values is None:
            return ()
        if len(values) != 7 or not all(isfinite(value) for value in values):
            raise UnsupportedGdbFeatureError("Invalid seven-parameter datum transform")
        if self.get("version") is not None:
            # Binary IPJ uses radians and a multiplier. REG uses arcseconds and ppm.
            factor = 180 * 3600 / pi
            scale = (values[6] - 1) * 1e6 if values[6] else 0.0
            shifted = (*values[:3], *(value * factor for value in values[3:6]), scale)
        else:
            shifted = values
        if not all(isfinite(value) for value in shifted):
            raise UnsupportedGdbFeatureError("Datum transform exceeds the supported range")
        return shifted if any(shifted) else ()

    def to_wkt1(self) -> str:
        """Serialize the native CRS as OGC WKT1 using its stored geodetic parameters."""
        method, rf, params = self._definition()
        name = self.get("name") or "Unnamed CRS"
        datum = self.get("datum") or self.get("datum_transform") or name
        geog_name = name if method == 1 else datum
        # Use the WKT1 datum alias recognized by GDAL for EPSG comparisons.
        if datum == "WGS 84":
            datum = "WGS_1984"
        spheroid = f'SPHEROID[{_quote(self["ellipsoid"])},{self["a"]},{rf}]'
        shift = self._towgs84()
        towgs = ',TOWGS84[' + ','.join(map(str, shift)) + ']' if shift else ''
        epsg = self.to_epsg()
        auth = f',AUTHORITY["EPSG","{epsg}"]' if epsg is not None else ''
        angular_scale = (pi / 180) * self["unit_scale"] if method == 1 else pi / 180
        angular_unit = self.get("units") if method == 1 else None
        angular_unit = "degree" if angular_unit in (None, "", "dega") else angular_unit
        geog = (
            f'GEOGCS[{_quote(geog_name)},DATUM[{_quote(datum)},{spheroid}{towgs}],'
            f'PRIMEM["{"Reference meridian" if self["prime_meridian"] else "Greenwich"}",'
            f'{self["prime_meridian"]}],'
            f'UNIT[{_quote(angular_unit)},{angular_scale}]'
        )
        if method == 1:
            return f"{geog}{auth}]"
        parameters = ''.join(f',PARAMETER["{label}",{value}]'
                             for (label, _, _), value in zip(_TM_PARAMETERS, params))
        unit = self.get("units") or "unknown"
        unit = "metre" if unit == "m" else unit
        return (f'PROJCS[{_quote(name)},{geog}],PROJECTION["Transverse_Mercator"]'
                f'{parameters},UNIT[{_quote(unit)},{self["unit_scale"]}]{auth}]')

    def to_proj4(self) -> str:
        """Serialize equivalent native projection, ellipsoid and transform parameters."""
        method, rf, params = self._definition()
        parts = ["+proj=tmerc" if method == 11 else "+proj=longlat", f'+a={self["a"]}']
        parts.append(f"+rf={rf}" if rf else f'+b={self["a"]}')
        if self["prime_meridian"]:
            parts.append(f'+pm={self["prime_meridian"]}')
        if method == 11:
            params[3] *= self["unit_scale"]
            params[4] *= self["unit_scale"]
            parts.extend(f"+{key}={value}" for (_, _, key), value in zip(_TM_PARAMETERS, params))
            parts.append(f'+to_meter={self["unit_scale"]}')
        elif self["unit_scale"] != 1:
            raise UnsupportedGdbFeatureError("PROJ4 longlat requires angular units of degrees")
        shift = self._towgs84()
        if shift:
            parts.append("+towgs84=" + ",".join(map(str, shift)))
        return " ".join([*parts, "+no_defs", "+type=crs"])

    def to_pyproj(self):
        """Create a pyproj CRS. Requires the optional pyproj package."""
        from pyproj import CRS

        return CRS.from_wkt(self.to_wkt1())

