from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from deproc.core.interfaces.parser.models import SymbolID
from deproc.core.runtime import EntityRegistry

from ..linker.models import PythonNamespacePackage, PythonPackage
from ..parser.models import PythonModule

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ShadowedNamespacePortion:
    fqn: str
    path: str
    registry_index: int
    detached_ids: tuple[SymbolID, ...]


@dataclass(frozen=True)
class RegularPackageConflict:
    fqn: str
    source_root_ids: tuple[str | None, ...]


def _shadows(regular_fqns: set[str], fqn: str) -> bool:
    return any(
        fqn == regular or fqn.startswith(f"{regular}.") for regular in regular_fqns
    )


def _root_label(
    root_id: str | None, root_labels: Mapping[str | None, str] | None
) -> str:
    if root_labels is not None and root_id in root_labels:
        return root_labels[root_id]
    return root_id if root_id is not None else "<no root id>"


def _log_shadowed(fqn: str, removed: int) -> None:
    logger.warning(
        "namespace portion '%s' is shadowed by a regular package of the "
        "same name in another root; its %d module(s) are not indexed",
        fqn,
        removed,
    )


def _remove_subtrees(registry: EntityRegistry, entity_ids: Sequence[SymbolID]) -> None:
    children: dict[SymbolID, list[SymbolID]] = {}
    for entity in registry.values():
        if entity.parent_id is not None:
            children.setdefault(entity.parent_id, []).append(entity.id)
    for entity_id in entity_ids:
        entity = registry.get(entity_id)
        if entity is None:
            continue
        parent = registry.get(entity.parent_id) if entity.parent_id else None
        if isinstance(parent, (PythonNamespacePackage, PythonPackage)):
            parent.submodule_ids = [
                child_id for child_id in parent.submodule_ids if child_id != entity_id
            ]
        pending = [entity_id]
        while pending:
            current = pending.pop()
            pending.extend(children.get(current, ()))
            registry.remove(current)


def _drop_losing_packages(
    registries: Sequence[EntityRegistry],
    root_labels: Mapping[str | None, str] | None,
) -> None:
    by_fqn: dict[str, list[tuple[int, PythonPackage]]] = {}
    for index, registry in enumerate(registries):
        for entity in registry.values():
            if isinstance(entity, PythonPackage):
                by_fqn.setdefault(entity.fqn, []).append((index, entity))
    for fqn in sorted(by_fqn, key=lambda name: (name.count("."), name)):
        present = sorted(
            (
                (index, package)
                for index, package in by_fqn[fqn]
                if package.id in registries[index]
            ),
            key=lambda item: item[0],
        )
        if len({index for index, _ in present}) < 2:
            continue
        winner_index, winner = present[0]
        losers = [item for item in present if item[0] != winner_index]
        for index, package in losers:
            _remove_subtrees(registries[index], [package.id])
        logger.warning(
            "regular package '%s' is defined in more than one root; using %s, "
            "ignoring %s",
            fqn,
            _root_label(winner.source_root_id, root_labels),
            ", ".join(
                _root_label(package.source_root_id, root_labels)
                for _, package in losers
            ),
        )


def find_regular_package_conflicts(
    registries: Sequence[EntityRegistry],
) -> list[RegularPackageConflict]:
    by_fqn: dict[str, dict[SymbolID, PythonPackage]] = {}
    for registry in registries:
        for entity in registry.values():
            if isinstance(entity, PythonPackage):
                by_fqn.setdefault(entity.fqn, {})[entity.id] = entity
    return [
        RegularPackageConflict(
            fqn=fqn,
            source_root_ids=tuple(
                sorted(
                    (package.source_root_id for package in packages.values()),
                    key=lambda root_id: root_id or "",
                )
            ),
        )
        for fqn, packages in sorted(by_fqn.items())
        if len(packages) > 1
    ]


def _log_conflicts(
    conflicts: Sequence[RegularPackageConflict],
    root_labels: Mapping[str | None, str] | None,
) -> None:
    for conflict in conflicts:
        logger.warning(
            "regular package '%s' is defined in more than one root (%s); Python "
            "imports only the first one on its path, and all of them stay indexed",
            conflict.fqn,
            ", ".join(
                _root_label(root_id, root_labels)
                for root_id in conflict.source_root_ids
            ),
        )


def apply_regular_package_precedence(
    registries: Sequence[EntityRegistry],
    *,
    root_labels: Mapping[str | None, str] | None = None,
) -> list[ShadowedNamespacePortion]:
    """Keep only the packages and modules Python would import from these roots.

    A namespace portion in one registry is shadowed when a different registry
    holds a regular package (one with ``__init__.py``) of the same name, or of
    an ancestor name. Python then never imports that portion, so it is removed
    with the modules under it. When several registries define a regular
    package of the same name, the first registry's copy is kept and the others
    are removed with everything under them. A warning is logged for each.

    Args:
        registries: The per-root link results, before they are merged, in
            Python path order.
        root_labels: Names for roots in the warnings, by source root id.
            Unlabelled roots show their id.

    Returns:
        The shadowed portions, with the IDs of the modules removed under each.
    """
    regular_by_registry = [
        {
            entity.fqn
            for entity in registry.values()
            if isinstance(entity, PythonPackage)
        }
        for registry in registries
    ]
    shadowed: list[ShadowedNamespacePortion] = []
    for index, registry in enumerate(registries):
        foreign_regular = {
            fqn
            for other, fqns in enumerate(regular_by_registry)
            if other != index
            for fqn in fqns
        }
        if not foreign_regular:
            continue
        candidates = sorted(
            (
                entity
                for entity in registry.values()
                if isinstance(entity, PythonNamespacePackage)
                and _shadows(foreign_regular, entity.fqn)
            ),
            key=lambda entity: (entity.fqn, entity.path),
        )
        for container in candidates:
            if container.id not in registry:
                continue
            detached = _drop_portion(registry, container)
            portion = ShadowedNamespacePortion(
                fqn=container.fqn,
                path=container.path,
                registry_index=index,
                detached_ids=tuple(detached),
            )
            shadowed.append(portion)
            _log_shadowed(container.fqn, len(detached))
    _drop_losing_packages(registries, root_labels)
    return shadowed


def apply_regular_package_precedence_to_registry(
    registry: EntityRegistry,
    *,
    root_labels: Mapping[str | None, str] | None = None,
) -> list[ShadowedNamespacePortion]:
    regular: dict[str, list[PythonPackage]] = {}
    for entity in registry.values():
        if isinstance(entity, PythonPackage):
            regular.setdefault(entity.fqn, []).append(entity)
    _log_conflicts(find_regular_package_conflicts([registry]), root_labels)
    if not regular:
        return []

    containers = sorted(
        (
            entity
            for entity in registry.values()
            if isinstance(entity, PythonNamespacePackage)
            and _shadows(set(regular), entity.fqn)
        ),
        key=lambda entity: (-entity.fqn.count("."), entity.fqn, entity.path),
    )
    shadowed: list[ShadowedNamespacePortion] = []
    for container in containers:
        if container.id not in registry:
            continue
        exact = container.fqn in regular
        regular_roots = {
            package.source_root_id
            for fqn, packages in regular.items()
            if _shadows({fqn}, container.fqn)
            for package in packages
        }
        owner = (
            min(
                regular[container.fqn],
                key=lambda package: (package.source_root_id or "", package.path),
            )
            if exact
            else None
        )
        kept: list[SymbolID] = []
        detached: list[SymbolID] = []
        for child_id in container.submodule_ids:
            child = registry.get(child_id)
            if child is None:
                continue
            if isinstance(child, PythonNamespacePackage):
                if owner is not None:
                    child.parent_id = owner.id
                    if child.id not in owner.submodule_ids:
                        owner.submodule_ids.append(child.id)
                else:
                    kept.append(child_id)
                continue
            if (
                owner is None
                and isinstance(child, PythonModule)
                and child.source_root_id in regular_roots
            ):
                kept.append(child_id)
                continue
            detached.append(child.id)
        _remove_subtrees(registry, detached)
        removed = owner is not None or (bool(detached) and not kept)
        if removed:
            parent = registry.get(container.parent_id) if container.parent_id else None
            if isinstance(parent, (PythonNamespacePackage, PythonPackage)):
                parent.submodule_ids = [
                    entity_id
                    for entity_id in parent.submodule_ids
                    if entity_id != container.id
                ]
            registry.remove(container.id)
        else:
            container.submodule_ids = kept
        if removed or detached:
            shadowed.append(
                ShadowedNamespacePortion(
                    fqn=container.fqn,
                    path=container.path,
                    registry_index=0,
                    detached_ids=tuple(sorted(detached)),
                )
            )
            _log_shadowed(container.fqn, len(detached))
    shadowed.sort(key=lambda portion: (portion.fqn, portion.path))
    return shadowed


def _drop_portion(
    registry: EntityRegistry, container: PythonNamespacePackage
) -> list[SymbolID]:
    removed: list[SymbolID] = []
    pending = [container]
    while pending:
        current = pending.pop()
        for child_id in current.submodule_ids:
            child = registry.get(child_id)
            if isinstance(child, PythonNamespacePackage):
                pending.append(child)
            elif child is not None:
                removed.append(child.id)
    _remove_subtrees(registry, [container.id])
    return sorted(removed)


__all__ = [
    "RegularPackageConflict",
    "ShadowedNamespacePortion",
    "apply_regular_package_precedence",
    "apply_regular_package_precedence_to_registry",
    "find_regular_package_conflicts",
]
