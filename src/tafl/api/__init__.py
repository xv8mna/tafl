"""The plugin API: the only part of ``tafl`` that plugins may import.

Everything exported here is a stable contract. Changes must stay backwards compatible while
``API_VERSION`` stays the same. A plugin can declare the API version it needs (e.g.
``REQUIRES_API = 2``): apps with an older API don't load it and say why. The one exception was
version 0.2.0, which renamed the package with the app: plugins import from ``tafl.api`` instead
of ``etl_tool.api``, and the base class ``EtlError`` is ``TaflError`` now.

A minimal plugin::

    from tafl.api import P, action, col

    @action("example.upper", "Upper-case a column", category="Text",
            params=[P.Column("column", "Column")],
            summary="Upper-case {column}")
    def upper(df, p, ctx):
        \"\"\"Turns all text in the column into capital letters.\"\"\"
        return df.with_columns(col(p.column).str.to_uppercase())

An action takes the columns that settings or the data name with ``col(name)`` or
``cols(names)``, never with ``pl.col(name)`` or as names in text: Polars reads ``*`` as all
columns and a name that starts with ``^`` and ends with ``$`` as a pattern (see ``names``).
Import ``col``, ``cols`` and ``selector`` by name, as above: ``from tafl.api import *`` leaves
them out, so that it doesn't replace Polars' ``col`` in a plugin that imported that first.

An action raises ``ActionError("...")`` for a problem the user can fix: the step shows the
message as an error. To end its table at this step without an error, e.g. when there is nothing
to do, it raises ``SkipRest("No new orders")``: the step shows the message, the steps after it
are skipped, and the table's result is the table that went into the step (or the table given as
``SkipRest(message, df)``; for an import without one, an empty table). When that result has no
rows, a step of another table that uses it ends that table too.
"""

from tafl import APP_NAME

from . import detection, dtypes, endpoints, expressions, files, parameters, ranges, xlsx
from . import params as P
from .action import Action, AddedColumn, Kind, action, file_fingerprint
from .context import Context, Mode
from .database import (
    Connector,
    Database,
    all_results,
    connector,
    frame_from_cursor,
    make_series,
    split_name,
    text_length,
    unique_names,
)
from .endpoints import Endpoint, file_endpoint
from .errors import ActionError, Cancelled, SkipRest, TaflError
from .files import (
    combine,
    find_files,
    source_columns,
    source_endpoints,
    source_files,
    source_params,
    source_summary,
    sources_fingerprint,
)
from .names import col, cols, selector  # noqa: F401 (by name only, not in __all__: see above)
from .params import Params, ValidationContext

API_VERSION = 1

__all__ = [
    "APP_NAME",
    "API_VERSION",
    "Action",
    "ActionError",
    "AddedColumn",
    "Cancelled",
    "Connector",
    "Context",
    "Database",
    "Endpoint",
    "Kind",
    "Mode",
    "P",
    "Params",
    "SkipRest",
    "TaflError",
    "ValidationContext",
    "action",
    "combine",
    "all_results",
    "connector",
    "detection",
    "dtypes",
    "endpoints",
    "expressions",
    "file_endpoint",
    "file_fingerprint",
    "files",
    "find_files",
    "frame_from_cursor",
    "make_series",
    "parameters",
    "ranges",
    "source_columns",
    "source_endpoints",
    "source_files",
    "source_params",
    "source_summary",
    "split_name",
    "sources_fingerprint",
    "text_length",
    "unique_names",
    "xlsx",
]
