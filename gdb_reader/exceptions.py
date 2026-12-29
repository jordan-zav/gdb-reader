"""Public exceptions for the read-only GDB reader."""


class GdbError(Exception):
    """Base exception for errors interpreting GDB data."""


class GdbFormatError(GdbError):
    """The file is truncated, inconsistent, or structurally invalid."""


class UnsupportedGdbFeatureError(GdbError):
    """A format variant is outside the supported binary specification."""
