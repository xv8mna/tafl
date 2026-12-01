"""Project files: tables with their steps, plus database connections. Saved as JSON."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tafl import APP_NAME
from tafl.api import Action, P, ValidationContext

FORMAT = "tafl-project"
FORMAT_VERSION = 1
EXTENSION = ".tafl"
_MAX_NESTING = 100  # a project needs a few levels; a copy of it recurses, and stops at some hundred
_TABLE_ID = re.compile(r"t[0-9]+")  # the ids the app gives tables: t1, t2, ...
# What a project file can hold (Tafl's ranges): names of at most 1,000 characters (a name of 10
# million took 37 s to open), ids of at most 64, and a table's id of t and at most 18 digits (beyond
# 4,300 digits Python reads no number)
NAME_CHARACTERS = 1_000
ID_CHARACTERS = 64
ID_DIGITS = 18
_LONGEST_NAME = 255  # characters in the name of a file in Windows (an emoji counts twice)
_TEMPORARY = ".tmp"  # the end of the name of the file that a save writes first


class ProjectError(Exception):
    """The project file is invalid, or a table/connection does not exist."""


# Whether a step or table is on, and whether a group is collapsed: read as the value of a setting
# that is on or off ("false", "no" and "0" are off; nothing or "" is the default)
_STEP_ON = P.Bool("enabled", "Step is on", default=True)
_TABLE_ON = P.Bool("enabled", "Table is on", default=True)
_COLLAPSED = P.Bool("collapsed", "Collapsed", default=False)


def _read_on(flag: P.Bool, stored: Any) -> tuple[bool, Any]:
    """The stored value as true or false, and None; or, for a value that is neither (e.g. "maybe"),
    the default and that value, which is kept: the step or table stops with ``_problem``."""
    value = flag.normalize(stored)
    return (value, None) if isinstance(value, bool) else (flag.default, stored)


def _problem(flag: P.Bool, stored: Any) -> str | None:
    """'Step is on: "maybe" is not true or false', or None for a stored value that was true or false."""
    return None if stored is None else flag.check(stored, ValidationContext(), {})[0]


@dataclass
class Step:
    action: str
    params: dict[str, Any] = field(default_factory=dict)
    id: str = ""
    version: int = 1  # version of the action that wrote ``params`` (see Action.migrate)
    enabled: bool = True
    note: str = ""
    # "enabled" as a project file stored it when it is neither true nor false (e.g. "maybe"): kept
    # until the step is switched on or off, and the step stops with ``enabled_problem``
    stored_enabled: Any = None

    @property
    def enabled_problem(self) -> str | None:
        return _problem(_STEP_ON, self.stored_enabled)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"id": self.id, "action": self.action, "version": self.version}
        if self.stored_enabled is not None:
            data["enabled"] = self.stored_enabled
        elif not self.enabled:
            data["enabled"] = False
        if self.note:
            data["note"] = self.note
        data["params"] = self.params
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Step:
        enabled, stored = _read_on(_STEP_ON, data.get("enabled"))
        return cls(
            action=str(data["action"]),
            params=dict(data.get("params") or {}),
            id=str(data.get("id") or ""),
            version=int(data.get("version", 1)),
            enabled=enabled,
            note=str(data.get("note") or ""),
            stored_enabled=stored,
        )


@dataclass
class Table:
    name: str
    id: str = ""
    steps: list[Step] = field(default_factory=list)
    note: str = ""
    position: tuple[float, float] | None = None  # where the table sits on the project map
    group: str = ""  # id of the group the table belongs to ("" = none)
    enabled: bool = True  # a table that is off is not calculated, and tables using it are skipped
    filters: list[dict[str, Any]] = field(default_factory=list)  # instant filters of the data grid (ui.filters)
    stored_enabled: Any = None  # as Step.stored_enabled: the table's calculation stops with enabled_problem

    @property
    def enabled_problem(self) -> str | None:
        return _problem(_TABLE_ON, self.stored_enabled)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"id": self.id, "name": self.name}
        if self.stored_enabled is not None:
            data["enabled"] = self.stored_enabled
        elif not self.enabled:
            data["enabled"] = False
        if self.note:
            data["note"] = self.note
        if self.group:
            data["group"] = self.group
        if self.position is not None:
            data["position"] = _position_to_json(self.position)
        if self.filters:
            data["filters"] = [dict(f) for f in self.filters]
        data["steps"] = [s.to_dict() for s in self.steps]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Table:
        enabled, stored = _read_on(_TABLE_ON, data.get("enabled"))
        return cls(
            name=str(data["name"]),
            id=str(data.get("id") or ""),
            steps=[Step.from_dict(s) for s in data.get("steps") or []],
            note=str(data.get("note") or ""),
            position=_position_from_json(data.get("position")),
            group=str(data.get("group") or ""),
            enabled=enabled,
            filters=[dict(f) for f in data.get("filters") or [] if isinstance(f, dict) and f.get("column")],
            stored_enabled=stored,
        )


@dataclass
class Group:
    """A named, colored set of tables, shown as a frame on the project map. A collapsed group
    is drawn as one box (at ``position``) instead of its tables."""

    name: str
    id: str = ""
    color: str = "blue"  # a key of tafl.ui.theme.GROUP_COLORS
    collapsed: bool = False
    position: tuple[float, float] | None = None  # where the collapsed box sits

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"id": self.id, "name": self.name, "color": self.color}
        if self.collapsed:
            data["collapsed"] = True
        if self.position is not None:
            data["position"] = _position_to_json(self.position)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Group:
        return cls(
            name=str(data.get("name") or "Group"),
            id=str(data.get("id") or ""),
            color=str(data.get("color") or "blue"),
            collapsed=_read_on(_COLLAPSED, data.get("collapsed"))[0],  # another value: the default (it is only the view)
            position=_position_from_json(data.get("position")),
        )


def _position_to_json(position: tuple[float, float]) -> list[int]:
    return [round(position[0]), round(position[1])]


def _position_from_json(value: Any) -> tuple[float, float] | None:
    if isinstance(value, list) and len(value) == 2 and all(isinstance(v, (int, float)) and math.isfinite(v) for v in value):
        return float(value[0]), float(value[1])
    return None


@dataclass
class Connection:
    name: str
    type: str  # connector id, e.g. "sqlserver" or "sqlite"
    settings: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "type": self.type, "settings": self.settings}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Connection:
        return cls(name=str(data["name"]), type=str(data["type"]), settings=dict(data.get("settings") or {}))


@dataclass
class Parameter:
    """A value the settings of steps use as ``{name}``: fixed, or a formula when it starts with
    ``=`` (see ``tafl.api.parameters``)."""

    name: str
    value: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "value": self.value}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Parameter:
        value = data.get("value")
        return cls(name=str(data["name"]), value="" if value is None else str(value))


@dataclass
class Project:
    name: str = "Untitled"
    tables: list[Table] = field(default_factory=list)
    connections: list[Connection] = field(default_factory=list)
    groups: list[Group] = field(default_factory=list)
    parameters: list[Parameter] = field(default_factory=list)
    path: Path | None = field(default=None, compare=False)
    digest: str = field(default="", compare=False)  # SHA-256 of the file as it was last read or written

    @property
    def directory(self) -> Path | None:
        """Folder of the project file; relative paths in steps are relative to it."""
        return self.path.parent if self.path else None

    # --- lookup ---------------------------------------------------------------------------

    def find_table(self, ref: str, *, by_name: bool = True) -> Table | None:
        """Table by id, or else by name (case-insensitive). Without ``by_name`` by id only: when
        the table with that id is gone, another one whose name looks like the id is not it (ids
        are t1, t2, ...). For the table that a step's setting names, see ``used_table``."""
        for table in self.tables:
            if table.id == ref:
                return table
        if not by_name:
            return None
        lowered = ref.lower()
        for table in self.tables:
            if table.name.lower() == lowered:
                return table
        return None

    def used_table(self, ref: str) -> Table | None:
        """The table that a step's setting names. The app stores the table's id there; a project
        file written by hand may hold its name. A text shaped like an id finds no table by its
        name: when the table with that id is gone, the step must not use one named like the id."""
        return self.find_table(ref, by_name=_TABLE_ID.fullmatch(ref) is None)

    def table_finder(self) -> Callable[[str], Table | None]:
        """``used_table`` for many texts at once (a step can list thousands of tables): the tables
        are looked up by id and by name in dicts, made once."""
        by_id: dict[str, Table] = {}
        by_name: dict[str, Table] = {}
        for table in self.tables:  # the first of each, as find_table finds it
            by_id.setdefault(table.id, table)
            by_name.setdefault(table.name.lower(), table)
        return lambda ref: by_id.get(ref) or (None if _TABLE_ID.fullmatch(ref) else by_name.get(ref.lower()))

    def table(self, ref: str) -> Table:
        table = self.find_table(ref)
        if table is None:
            raise ProjectError(f"There is no table '{ref}'")
        return table

    def connection(self, name: str) -> Connection | None:
        lowered = name.lower()
        return next((c for c in self.connections if c.name.lower() == lowered), None)

    def group(self, group_id: str) -> Group | None:
        return next((g for g in self.groups if g.id == group_id), None)

    def members(self, group_id: str) -> list[Table]:
        """The tables of a group, in project order."""
        return [t for t in self.tables if t.group == group_id]

    # --- editing --------------------------------------------------------------------------

    def add_table(self, name: str) -> Table:
        if self.find_table(name) is not None:
            raise ProjectError(f"A table named '{name}' already exists")
        table = Table(name=name, id=self._new_id("t"))
        self.tables.append(table)
        return table

    def add_step(
        self,
        table: Table | str,
        action: Action | str,
        params: dict[str, Any] | None = None,
        *,
        version: int | None = None,
        index: int | None = None,
    ) -> Step:
        """Add a step. Pass the ``Action`` itself so the step records the version of the action
        that its parameters are written for; with an action id, ``version`` defaults to 1."""
        target = table if isinstance(table, Table) else self.table(table)
        if isinstance(action, Action):
            action_id, version = action.id, action.version if version is None else version
        else:
            action_id, version = action, 1 if version is None else version
        step = Step(action=action_id, params=dict(params or {}), id=self._new_id("s"), version=version)
        if index is None:
            target.steps.append(step)
        else:
            target.steps.insert(index, step)
        return step

    def add_group(self, name: str, color: str = "blue") -> Group:
        group = Group(name=name, id=self._new_id("g"), color=color)
        self.groups.append(group)
        return group

    def add_connection(self, name: str, type: str, **settings: Any) -> Connection:
        if self.connection(name) is not None:
            raise ProjectError(f"A connection named '{name}' already exists")
        connection = Connection(name=name, type=type, settings=settings)
        self.connections.append(connection)
        return connection

    def _new_id(self, prefix: str) -> str:
        used = {t.id for t in self.tables} | {s.id for t in self.tables for s in t.steps} | {g.id for g in self.groups}
        if prefix == "t":  # nor the id of a deleted table that a step still names: the step would use the new table
            used |= {text for t in self.tables for s in t.steps for text in _texts(s.params)}
        # At most 4000 digits: Python turns no text of more than 4300 digits into a number
        numbers = [int(m.group(1)) for u in used if (m := re.fullmatch(rf"{prefix}([0-9]{{1,4000}})", u))]
        return _free_id(prefix, max(numbers, default=0) + 1, used)

    # --- files ----------------------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "format": FORMAT,
            "format_version": FORMAT_VERSION,
            "name": self.name,
            "connections": [c.to_dict() for c in self.connections],
        }
        if self.groups:
            data["groups"] = [g.to_dict() for g in self.groups]
        if self.parameters:
            data["parameters"] = [p.to_dict() for p in self.parameters]
        data["tables"] = [t.to_dict() for t in self.tables]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any], path: Path | None = None) -> Project:
        if data.get("format") != FORMAT:
            raise ProjectError(f"This is not a project file of {APP_NAME} (they end with {EXTENSION})")
        version = int(data.get("format_version", 1))
        if version > FORMAT_VERSION:
            raise ProjectError(f"The project was saved by a newer app (format {version})")
        project = cls(
            name=str(data.get("name") or "Untitled"),
            tables=[Table.from_dict(t) for t in data.get("tables") or []],
            connections=[Connection.from_dict(c) for c in data.get("connections") or []],
            groups=[Group.from_dict(g) for g in data.get("groups") or []],
            parameters=[Parameter.from_dict(p) for p in data.get("parameters") or []],
            path=path,
        )
        if (problem := project.range_problem()) is not None:
            raise ProjectError(f"The project can't be opened: {problem}")
        project._repair_ids()
        return project

    def range_problem(self) -> str | None:
        """What a project file can't hold (Tafl's ranges): a name of a project, table, group,
        parameter or connection of more than 1,000 characters, an id of more than 64, or a table's
        id of t and more than 18 digits. None when all fit."""
        named = [("the project", self.name)]
        named += [(f"table {n}", t.name) for n, t in enumerate(self.tables, 1)]
        named += [(f"group {n}", g.name) for n, g in enumerate(self.groups, 1)]
        named += [(f"parameter {n}", p.name) for n, p in enumerate(self.parameters, 1)]
        named += [(f"connection {n}", c.name) for n, c in enumerate(self.connections, 1)]
        for what, name in named:
            if len(name) > NAME_CHARACTERS:
                return (
                    f"the name of {what} has {len(name):,} characters (“{_start(name)}”), and a name can have at most "
                    f"{NAME_CHARACTERS:,}"
                )
        items = [(f"table {n}", t.id) for n, t in enumerate(self.tables, 1)]
        items += [(f"group {n}", g.id) for n, g in enumerate(self.groups, 1)]
        items += [(f"step {k} of table {n}", s.id) for n, t in enumerate(self.tables, 1) for k, s in enumerate(t.steps, 1)]
        for what, item in items:
            if len(item) > ID_CHARACTERS:
                return f"the id of {what} has {len(item):,} characters (“{_start(item)}”), and an id can have at most {ID_CHARACTERS}"
        for n, table in enumerate(self.tables, 1):
            if _TABLE_ID.fullmatch(table.id) and len(table.id) > ID_DIGITS + 1:
                return f"the id of table {n} is t and {len(table.id) - 1} digits (“{_start(table.id)}”), and a table's id has at most {ID_DIGITS}"
        return None

    def save(self, path: str | Path | None = None) -> Path:
        """Write the project; the file is replaced atomically, so a crash can't corrupt it."""
        target = Path(path) if path is not None else self.path
        if target is None:
            raise ProjectError("No file name given")
        target = target.resolve()
        if (length := _units(target.name)) > _LONGEST_NAME:  # (worded as the file actions word it)
            start = target.name if len(target.name) <= 60 else f"{target.name[:50]}…"
            raise ProjectError(f"A file name can have at most {_LONGEST_NAME} characters (an emoji counts as 2): {start} has {length:,}")
        if (problem := self.range_problem()) is not None:  # a file that wouldn't open again
            raise ProjectError(f"The project can't be saved: {problem}")
        try:
            data = (json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        except (TypeError, ValueError, ArithmeticError) as e:
            raise ProjectError(f"The project holds a value that can't be stored in its file: {e}") from e
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=_temporary_start(target.name), suffix=_TEMPORARY, dir=target.parent)
        except PermissionError:
            raise ProjectError(f"No permission to save in {target.parent}: save the project in another folder") from None
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, target)
        except BaseException as error:
            Path(tmp).unlink(missing_ok=True)
            if isinstance(error, PermissionError) and target.is_file() and not os.access(target, os.W_OK):
                raise ProjectError(f"{target.name} is read-only, so it can't be saved") from None
            raise
        self.path = target
        self.digest = hashlib.sha256(data).hexdigest()
        return target

    @classmethod
    def load(cls, path: str | Path) -> Project:
        file = Path(path).resolve()
        raw = file.read_bytes()
        try:
            text = raw.decode("utf-8-sig")  # also with the BOM some editors write
        except UnicodeDecodeError as e:
            raise ProjectError(f"The project file {file.name} can't be read: it is not UTF-8 text") from e
        try:
            data = json.loads(text)
        except RecursionError as e:  # Python 3.12 and 3.13 stop reading at about 1,000 levels
            raise ProjectError(f"The project file {file.name} is damaged: its data is nested too deeply") from e
        except ValueError as e:  # includes json.JSONDecodeError
            raise ProjectError(f"The project file {file.name} is damaged: {e}") from e
        if _nested_too_deeply(data):
            raise ProjectError(f"The project file {file.name} is damaged: its data is nested too deeply")
        if _SURROGATE_ESCAPE.search(text):  # UTF-8 has no surrogates: only a "\ud800" in the JSON brings one
            data = _whole_characters(data)
        try:
            project = cls.from_dict(data, path=file)
        except ProjectError:
            raise
        except Exception as e:  # valid JSON, but parts are missing or of the wrong kind
            problem = _content_problem(data) or f"{type(e).__name__}: {e}"
            raise ProjectError(f"The project file {file.name} is damaged: {problem}") from e
        if (twice := _name_used_twice(project.tables)) is not None:
            raise ProjectError(f"The project file {file.name} can't be opened: {twice}")
        project.digest = hashlib.sha256(raw).hexdigest()
        return project

    def _repair_ids(self) -> None:
        """Give tables/steps/groups that lack an id (or share one) a fresh one; forget group
        memberships of groups that don't exist."""
        seen: set[str] = set()
        for item in [*self.groups, *self.tables, *(s for t in self.tables for s in t.steps)]:
            if not item.id or item.id in seen:
                item.id = ""
            seen.add(item.id)
        highest: dict[str, int] = {}

        def new_id(prefix: str) -> str:  # as _new_id, which takes too long for many items without an id
            if prefix not in highest:
                numbers = [int(m.group(1)) for u in seen if (m := re.fullmatch(rf"{prefix}(\d+)", u))]
                highest[prefix] = max(numbers, default=0)
            found = _free_id(prefix, highest[prefix] + 1, seen)
            highest[prefix] = int(found[len(prefix) :])
            seen.add(found)
            return found

        for group in self.groups:
            if not group.id:
                group.id = new_id("g")
        groups = {g.id for g in self.groups}
        for table in self.tables:
            if not table.id:
                table.id = new_id("t")
            if table.group not in groups:
                table.group = ""
            for step in table.steps:
                if not step.id:
                    step.id = new_id("s")


def _name_used_twice(tables: list[Table]) -> str | None:
    """Why the project can't have these tables: two of them have the same name (upper and lower case
    count as the same, as everywhere a table is found by its name). The app never writes such a
    file; in one written by hand, the steps would use the first of them, until the order changed."""
    first: dict[str, Table] = {}
    for table in tables:
        other = first.setdefault(table.name.lower(), table)
        if other is not table:
            names = f"“{_shown(other.name)}” ({_shown(other.id)}) and “{_shown(table.name)}” ({_shown(table.id)})"
            same = "the same name" if other.name == table.name else "the same name (upper and lower case count as the same)"
            return f"the tables {names} have {same}. Each table needs a name of its own: rename one of them in the file."
    return None


_LINE_BREAK = re.compile(r"\r\n|[\n\r\v\f\x1c-\x1e\x85  ]")  # what ends a line of text (str.splitlines)


def _shown(text: str) -> str:
    """A name or an id of a file for a message: on one line (a line break shows as ⏎), and cut
    when it is long."""
    text = _LINE_BREAK.sub("⏎", text)
    return text if len(text) <= 60 else text[:50] + "…"


def _free_id(prefix: str, number: int, used: set[str]) -> str:
    """The id ``prefix`` and ``number``, or the next one that isn't ``used``; from the lowest one up
    when it would have more than ``ID_DIGITS`` digits (a project file that a program wrote can have
    an id of 18 nines)."""
    if number >= 10**ID_DIGITS:
        number = 1
    while f"{prefix}{number}" in used:
        number += 1
    return f"{prefix}{number}"


def _start(text: str) -> str:
    """The start of a long text, for a message."""
    return text if len(text) <= 40 else text[:39] + "…"


def _units(text: str) -> int:
    """The length of ``text`` as Windows counts it in a file name (an emoji counts twice)."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _temporary_start(name: str) -> str:
    """The start of the name of the file that a save writes first, next to the project file:
    the file's name, shortened so that the whole name (with the 8 random characters of
    ``tempfile`` and .tmp) stays within the 255 characters of a file name."""
    room = _LONGEST_NAME - 8 - len(_TEMPORARY)
    while _units(name) > room:
        name = name[:-1]
    return name


def _texts(value: Any) -> Iterator[str]:
    """The texts in the settings of a step, also in lists and their rows: a step names a table by its
    id there. Also in a setting that is hidden now, and in the settings of an action whose plugin
    isn't installed, which ``Action.table_refs`` doesn't see."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for part in value.values():
            yield from _texts(part)
    elif isinstance(value, (list, tuple)):
        for part in value:
            yield from _texts(part)


_SURROGATE = re.compile(r"[\ud800-\udfff]")  # half of a character; a Python text holds only lone ones
_SURROGATE_ESCAPE = re.compile(r"\\u[dD][89a-fA-F]")  # how a JSON text writes one


def _whole_characters(data: Any) -> Any:
    """The data of a project file with each lone surrogate (half of a character, e.g. a
    "\\ud800" written by another program) replaced by U+FFFD, in texts and in keys. The file
    couldn't be saved with them, and Qt drops them. Call it after ``_nested_too_deeply``: it
    recurses."""
    if isinstance(data, str):
        return _SURROGATE.sub("\ufffd", data)
    if isinstance(data, list):
        return [_whole_characters(value) for value in data]
    if isinstance(data, dict):
        return {_whole_characters(key): _whole_characters(value) for key, value in data.items()}
    return data


def _nested_too_deeply(data: Any) -> bool:
    """Whether lists and objects go deeper than ``_MAX_NESTING`` levels. It goes through them
    level by level: recursing is what such data stops."""
    level = [data]
    for _ in range(_MAX_NESTING + 1):
        inner = [part.values() if isinstance(part, dict) else part for part in level if isinstance(part, (dict, list))]
        level = [value for values in inner for value in values]
    return bool(level)


def _content_problem(data: Any) -> str | None:
    """What makes the content of a project file unreadable, in words (None if nothing is found).
    It checks what ``Project.from_dict`` needs, for the message when that failed."""
    if not isinstance(data, dict):
        return f"it holds {_show(data)} instead of a project"
    problems: list[str] = []
    if not _converts(int, data.get("format_version", 1)):
        problems.append(f'"format_version" is {_show(data["format_version"])} instead of a whole number')
    for table, where in _parts(data, "tables", "table", ("name",), "", problems):
        if not _converts(iter, table.get("filters") or []):
            problems.append(f'the "filters" of {where} are {_show(table["filters"])} instead of a list')
        for step, at in _parts(table, "steps", "step", ("action",), f" of {where}", problems):
            if not _converts(dict, step.get("params") or {}):
                problems.append(f'the "params" of {at} are {_show(step["params"])} instead of an object')
            if not _converts(int, step.get("version", 1)):
                problems.append(f'the "version" of {at} is {_show(step["version"])} instead of a whole number')
    for connection, where in _parts(data, "connections", "connection", ("name", "type"), "", problems):
        if not _converts(dict, connection.get("settings") or {}):
            problems.append(f'the "settings" of {where} are {_show(connection["settings"])} instead of an object')
    _parts(data, "groups", "group", (), "", problems)
    _parts(data, "parameters", "parameter", ("name",), "", problems)
    return problems[0] if problems else None


def _parts(
    data: dict[str, Any], key: str, kind: str, required: tuple[str, ...], owner: str, problems: list[str]
) -> list[tuple[dict[str, Any], str]]:
    """The usable objects of a list in a project file, each with words for where it is (e.g.
    'table "Orders"'). What is wrong with the list or the others goes to ``problems``."""
    items = data.get(key) or []
    if not isinstance(items, list):
        problems.append(f'"{key}"{owner} is {_show(items)} instead of a list')
        return []
    usable = []
    for number, item in enumerate(items, start=1):
        name = item.get("name") if isinstance(item, dict) else None
        where = (f'{kind} "{name}"' if isinstance(name, str) and name else f"{kind} {number}") + owner
        if not isinstance(item, dict):
            problems.append(f"{where} is {_show(item)} instead of an object")
        elif missing := [k for k in required if k not in item]:
            problems.append(f'{where} has no "{missing[0]}"')
        else:
            usable.append((item, where))
    return usable


def _converts(convert: Any, value: Any) -> bool:
    try:
        convert(value)
    except Exception:
        return False
    return True


def _show(value: Any) -> str:
    """A value of a project file as it is written there, shortened."""
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 40 else text[:39] + "…"
