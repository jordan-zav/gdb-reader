"""Allow python -m gdb_reader."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
