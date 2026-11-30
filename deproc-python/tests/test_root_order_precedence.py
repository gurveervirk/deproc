import itertools
import json
import logging
import subprocess
import sys
from pathlib import Path

import pytest
from deproc.core.context import Context
from deproc.core.runtime import EntityRegistry
from deproc.plugins.python.linker.main import PythonLinker
from deproc.plugins.python.parser.main import PythonSourceParser
from deproc.plugins.python.parser.models import PythonModule
from deproc.plugins.python.utils.packages import apply_regular_package_precedence

PACKAGES_LOGGER = "deproc.plugins.python.utils.packages"

Layout = dict[str, dict[str, str]]

TWO_REGULAR: Layout = {
    "first": {"acme/__init__.py": "", "acme/one.py": "class One: pass\n"},
    "second": {"acme/__init__.py": "", "acme/two.py": "class Two: pass\n"},
}
NESTED_TWO_REGULAR: Layout = {
    "first": {"acme/__init__.py": "", "acme/sub/__init__.py": ""},
    "second": {
        "acme/__init__.py": "",
        "acme/sub/__init__.py": "",
        "acme/sub/deep.py": "class Deep: pass\n",
    },
}
NAMESPACE_WITH_REGULAR_SUB: Layout = {
    "portion": {"acme/sub/__init__.py": "", "acme/sub/x.py": "class X: pass\n"},
    "regular": {
        "acme/__init__.py": "",
        "acme/sub/__init__.py": "",
        "acme/sub/y.py": "class Y: pass\n",
    },
}
REGULAR_SUB_IN_TWO_PORTIONS: Layout = {
    "left": {"acme/sub/__init__.py": "", "acme/sub/x.py": "class X: pass\n"},
    "right": {"acme/sub/__init__.py": "", "acme/sub/y.py": "class Y: pass\n"},
}
REGULAR_AND_NAMESPACE: Layout = {
    "core": {"acme/__init__.py": "", "acme/a.py": "class A: pass\n"},
    "plugins": {"acme/billing.py": "class B: pass\n"},
}
THREE_ROOTS: Layout = {
    "r1": {"acme/one.py": "class One: pass\n"},
    "r2": {"acme/__init__.py": "", "acme/two.py": "class Two: pass\n"},
    "r3": {"acme/__init__.py": "", "acme/three.py": "class Three: pass\n"},
}
LAYOUTS = {
    "two-regular": TWO_REGULAR,
    "nested-two-regular": NESTED_TWO_REGULAR,
    "namespace-with-regular-sub": NAMESPACE_WITH_REGULAR_SUB,
    "regular-sub-in-two-portions": REGULAR_SUB_IN_TWO_PORTIONS,
    "regular-and-namespace": REGULAR_AND_NAMESPACE,
    "three-roots": THREE_ROOTS,
}

IMPORT_PROBE = """
import importlib, json, sys
roots, names = json.loads(sys.argv[1]), json.loads(sys.argv[2])
sys.path[:0] = roots
found = {}
for name in names:
    try:
        module = importlib.import_module(name)
    except ImportError:
        continue
    found[name] = module.__file__
print(json.dumps(found))
"""


def _write(base: Path, layout: Layout) -> None:
    for name, files in layout.items():
        for relative_path, source in files.items():
            path = base / name / relative_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source)


def _link_root(base: Path, name: str, files: dict[str, str]) -> EntityRegistry:
    context = Context(base_path=str(base / name))
    context.source_root_id = name
    context.entity_registry = EntityRegistry()
    modules = [
        PythonSourceParser().parse_file(str(base / name / relative_path), context)
        for relative_path in sorted(files)
    ]
    PythonLinker().link_files(modules, context)
    return context.entity_registry


def _registries(base: Path, layout: Layout, order) -> list[EntityRegistry]:
    _write(base, layout)
    return [_link_root(base, name, layout[name]) for name in order]


def _module_fqn(relative_path: str) -> str:
    parts = relative_path.removesuffix(".py").split("/")
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _imported_by_python(base: Path, layout: Layout, order) -> dict[str, tuple]:
    names = sorted(
        {_module_fqn(path) for files in layout.values() for path in files},
        key=lambda name: (name.count("."), name),
    )
    roots = [str((base / name).resolve()) for name in order]
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            IMPORT_PROBE,
            json.dumps(roots),
            json.dumps(names),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    found = {}
    for name, file in json.loads(result.stdout).items():
        location = Path(file).resolve()
        for root_name, root in zip(order, roots, strict=True):
            if location.is_relative_to(root):
                found[name] = (root_name, location.relative_to(root).as_posix())
    return found


def _indexed(registries: list[EntityRegistry]) -> dict[str, tuple]:
    indexed: dict[str, tuple] = {}
    for registry in registries:
        for entity in registry.values():
            if isinstance(entity, PythonModule):
                assert entity.fqn not in indexed, entity.fqn
                indexed[entity.fqn] = (entity.source_root_id, entity.path)
    return indexed


@pytest.mark.parametrize("name", sorted(LAYOUTS))
def test_indexed_modules_match_what_python_imports_in_every_root_order(tmp_path, name):
    layout = LAYOUTS[name]
    for index, order in enumerate(itertools.permutations(layout)):
        base = tmp_path / str(index)
        registries = _registries(base, layout, order)

        apply_regular_package_precedence(registries)

        assert _indexed(registries) == _imported_by_python(base, layout, order), order


@pytest.mark.parametrize("order", [("first", "second"), ("second", "first")])
def test_first_root_wins_and_the_other_copy_is_removed_with_its_contents(
    tmp_path, order
):
    registries = _registries(tmp_path, TWO_REGULAR, order)
    winner, loser = order
    kept, dropped = ("one", "two") if winner == "first" else ("two", "one")

    apply_regular_package_precedence(registries)

    merged = EntityRegistry()
    for registry in registries:
        merged.merge_from(registry)
    (package_id,) = merged.get_ids_by_fqn("acme")
    assert merged.get(package_id).source_root_id == winner
    assert len(merged.get_ids_by_fqn(f"acme.{kept}.{kept.title()}")) == 1
    assert merged.get_ids_by_fqn(f"acme.{dropped}") == set()
    assert merged.get_ids_by_fqn(f"acme.{dropped}.{dropped.title()}") == set()
    assert not any(
        getattr(entity, "source_root_id", None) == loser for entity in merged.values()
    )
    assert all(
        entity.parent_id is None or entity.parent_id in merged
        for entity in merged.values()
    )


def test_losing_copy_is_reported_once_with_the_winner_first(tmp_path, caplog):
    registries = _registries(tmp_path, NESTED_TWO_REGULAR, ("second", "first"))

    with caplog.at_level(logging.WARNING, logger=PACKAGES_LOGGER):
        apply_regular_package_precedence(
            registries,
            root_labels={
                "first": "/work/app [project]",
                "second": "/work/shared [source]",
            },
        )

    assert [r.getMessage() for r in caplog.records if r.name == PACKAGES_LOGGER] == [
        "regular package 'acme' is defined in more than one root; using "
        "/work/shared [source], ignoring /work/app [project]"
    ]


def test_losing_copies_are_listed_in_root_order(tmp_path, caplog):
    layout = {**TWO_REGULAR, "third": TWO_REGULAR["first"]}
    registries = _registries(tmp_path, layout, ("third", "second", "first"))

    with caplog.at_level(logging.WARNING, logger=PACKAGES_LOGGER):
        apply_regular_package_precedence(registries, root_labels={"second": "shared"})

    assert [r.getMessage() for r in caplog.records if r.name == PACKAGES_LOGGER] == [
        "regular package 'acme' is defined in more than one root; using third, "
        "ignoring shared, first"
    ]


def test_applying_precedence_again_changes_nothing(tmp_path):
    registries = _registries(
        tmp_path, NAMESPACE_WITH_REGULAR_SUB, ("portion", "regular")
    )
    apply_regular_package_precedence(registries)
    before = [set(registry.entities) for registry in registries]

    assert apply_regular_package_precedence(registries) == []
    assert [set(registry.entities) for registry in registries] == before
