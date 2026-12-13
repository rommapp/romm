"""The streaming island's layers import only downward: base, containers, sync, sessions, entry."""

import ast
from pathlib import Path

import pytest

ISLAND = Path(__file__).resolve().parents[3] / "islands" / "streaming"
PACKAGE = "islands.streaming"

# Lower rank imports nothing of a higher one. Root modules not listed are entry points.
RANK = {"base": 0, "containers": 1, "sync": 2, "sessions": 3, "entry": 4}
BASE_MODULES = {
    "background",
    "capabilities",
    "config",
    "languages",
    "notices",
    "protocol",
    "responses",
    "session_store",
}


def _layer(module: str) -> str:
    parts = module.removeprefix(f"{PACKAGE}.").split(".")
    if parts[0] in ("containers", "sync", "sessions"):
        return parts[0]
    return "base" if parts[0] in BASE_MODULES else "entry"


def _module_of(path: Path) -> str:
    relative = path.relative_to(ISLAND).with_suffix("")
    parts = [p for p in relative.parts if p != "__init__"]
    return ".".join([PACKAGE, *parts])


def _island_imports(path: Path) -> set[str]:
    imported: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module == PACKAGE:
                imported.update(f"{PACKAGE}.{alias.name}" for alias in node.names)
            elif node.module.startswith(f"{PACKAGE}."):
                imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(
                alias.name
                for alias in node.names
                if alias.name.startswith(f"{PACKAGE}.")
            )
    return imported


MODULES = sorted(
    path for path in ISLAND.rglob("*.py") if _layer(_module_of(path)) != "entry"
)


@pytest.mark.parametrize("path", MODULES, ids=lambda p: _module_of(p))
def test_a_layer_imports_nothing_above_it(path: Path) -> None:
    own = RANK[_layer(_module_of(path))]

    upward = sorted(
        module for module in _island_imports(path) if RANK[_layer(module)] > own
    )

    assert upward == []
