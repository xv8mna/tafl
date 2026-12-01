"""Menus listing the available actions, grouped by category; the entries that turn a step or a
table on or off."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu

from tafl.api import Action, Kind
from tafl.core import Registry

from .labels import tooltip_text

# Categories in the order a table is usually built; others follow alphabetically.
_ORDER = ["Import", "Rows", "Columns", "Text", "Calculate", "Combine", "Export", "Files", "Database"]


def fill_action_menu(menu: QMenu, registry: Registry, *, sources: bool, chosen: Callable[[Action], None]) -> None:
    """Fill ``menu`` with the source actions (first step of a table) or all other actions."""
    menu.clear()
    groups = registry.by_category()
    names = sorted(groups, key=lambda c: (_ORDER.index(c) if c in _ORDER else len(_ORDER), c))
    for category in names:
        actions = [a for a in groups[category] if (a.kind == Kind.SOURCE) == sources]
        if not actions:
            continue
        target = menu if sources else menu.addMenu(category)
        if sources and menu.actions():
            menu.addSeparator()
        for action in actions:
            entry = target.addAction(action.name, lambda a=action: chosen(a))
            entry.setToolTip(tooltip_text(action.description.split("\n\n")[0].replace("\n", " ")))
        target.setToolTipsVisible(True)
    menu.setToolTipsVisible(True)


def add_on_off(menu: QMenu, item: Any, switch: Callable[[bool], None], what: str = "") -> None:
    """"Turn off" for a step or table (``item``) that is on, "Turn on" for one that is off; ``what``:
    "step" gives "Turn step off". One whose file holds a value that is neither true nor false
    ("maybe": it stops with a message, and counts as on) gets both: either makes it a real on or
    off (only "Turn off" took two clicks to turn it on)."""
    name = f" {what}" if what else ""
    if item.stored_enabled is not None:
        menu.addAction(f"Turn{name} on", lambda: switch(True))
        menu.addAction(f"Turn{name} off", lambda: switch(False))
    elif item.enabled:
        menu.addAction(f"Turn{name} off", lambda: switch(False))
    else:
        menu.addAction(f"Turn{name} on", lambda: switch(True))


def all_on(items: Iterable[Any]) -> bool:
    """Whether every one of these steps or tables is really on (not one with an odd value in its
    file, see add_on_off): a menu then offers to turn them all off, else on."""
    return all(item.enabled and item.stored_enabled is None for item in items)


def fill_new_table_menu(
    menu: QMenu, registry: Registry, chosen: Callable[[Action], None], sheet: Callable[[bool], None]
) -> None:
    """Fill ``menu`` with the ways to start a table: a data sheet (``sheet(paste)``), then the
    source actions."""
    fill_action_menu(menu, registry, sources=True, chosen=chosen)
    entries = (
        ("Paste from clipboard", "A sheet with the data you copied, from a spreadsheet program, an ERP system, a web page or a mail", True),
        ("Empty sheet", "A sheet to type data into", False),
    )
    first = menu.actions()[0] if menu.actions() else None
    for text, tip, paste in entries:
        entry = QAction(text, menu)
        entry.setToolTip(tooltip_text(tip))
        entry.triggered.connect(lambda _checked=False, p=paste: sheet(p))
        menu.insertAction(first, entry)
    menu.insertSeparator(first)
