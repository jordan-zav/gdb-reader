"""Command-line inspection and export of read-only GDB databases."""

import argparse
import json
import sqlite3
from math import isfinite
from pathlib import Path

from .exceptions import GdbError
from .geo import to_csv, to_gdal_vrt, to_geojson, to_gpkg
from .reader import open_gdb

_EXPORTERS = {".gpkg": to_gpkg, ".geojson": to_geojson, ".vrt": to_gdal_vrt, ".csv": to_csv}


def _json_safe(value):
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_safe(item) for item in value]
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, float) and not isfinite(value):
        return None
    return value


def _parser():
    parser = argparse.ArgumentParser(prog="gdb-reader", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    info = commands.add_parser("info", help="Show database summary or full JSON metadata")
    info.add_argument("source", type=Path, metavar="file.gdb")
    info.add_argument("--json", action="store_true", help="Print metadata as JSON")
    for kind in ("lines", "channels"):
        listing = commands.add_parser(kind, help=f"List available {kind}")
        listing.add_argument("source", type=Path, metavar="file.gdb")
    export = commands.add_parser("export", help="Export native-coordinate features")
    export.add_argument("source", type=Path, metavar="file.gdb")
    export.add_argument("output", type=Path, metavar="output.{gpkg,geojson,vrt,csv}")
    export.add_argument("--mode", choices=("lines", "points"), default="lines")
    export.add_argument("--lines", nargs="+", help="Names of lines to export")
    export.add_argument("--channels", nargs="+", help="Names of point attributes to export")
    export.add_argument("--x", help="Override the X channel")
    export.add_argument("--y", help="Override the Y channel")
    export.add_argument("--z", help="Include a Z channel")
    export.add_argument("--layer", help="Set the name of the exported layer")
    export.add_argument("--expand-arrays", action="store_true", help="Write one field per array component")
    return parser


def main(argv=None):
    """Run the CLI and return the exit code."""
    parser = _parser()
    args = parser.parse_args(argv)
    command = args.command
    if command == "export":
        exporter = _EXPORTERS.get(args.output.suffix.lower())
        if exporter is None:
            parser.error("output extension must be .gpkg, .geojson, .vrt or .csv")
        if args.layer is not None and exporter is to_csv:
            parser.error("--layer is not available for CSV")
        if args.mode != "points" and (args.channels is not None or args.expand_arrays):
            parser.error("--channels and --expand-arrays require --mode points")
    try:
        with open_gdb(args.source) as db:
            if command == "info" and args.json:
                print(json.dumps(_json_safe(db.get_metadata()), indent=2, allow_nan=False))
            elif command == "info":
                crs = db.get_crs() or {}
                print(f"{args.source.name}: {len(db.list_lines())} lines, "
                      f"{len(db.list_channels())} channels")
                print(f"CRS: {crs.get('identifier') or crs.get('name') or 'unknown'}")
            elif command == "lines":
                for item in db.list_lines():
                    print(f'{item["name"]}\t{item["kind"]}\t{item["flight"]}')
            elif command == "channels":
                for item in db.list_channels():
                    print(f'{item["name"]}\t{item["dtype"]}\t{item["array"]}\t{item["unit"] or ""}')
            else:
                layer = {} if exporter is to_csv else {"layer": args.layer}
                exporter(db, args.output, mode=args.mode, lines=args.lines, channels=args.channels,
                         x_channel=args.x, y_channel=args.y, z_channel=args.z,
                         expand_arrays=args.expand_arrays, **layer)
    except (GdbError, OSError, KeyError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")
    return 0

