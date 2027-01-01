import json
import os
import posixpath

from deproc.core.context import Context
from deproc.core.interfaces import Linker

from ..parser.models import TypeScriptModule
from .models import TypeScriptDirectory, TypeScriptPackage


class TypeScriptLinker(
    Linker[TypeScriptModule, TypeScriptDirectory | TypeScriptPackage]
):
    def link_files(
        self, nodes: list[TypeScriptModule], context: Context
    ) -> list[TypeScriptDirectory | TypeScriptPackage]:
        directories: dict[str, TypeScriptDirectory] = {}
        manifests: dict[str, TypeScriptPackage] = {}
        nearest: dict[str, str | None] = {}
        packages: dict[str, TypeScriptPackage | None] = {}

        def directory_for(path: str) -> TypeScriptDirectory:
            if path not in directories:
                directories[path] = TypeScriptDirectory(
                    path=path,
                    fqn=path,
                    name=posixpath.basename(path),
                    source_root_id=context.source_root_id,
                )
                parent = posixpath.dirname(path)
                if parent:
                    parent_directory = directory_for(parent)
                    directories[path].parent_id = parent_directory.id
                    parent_directory.subdirectory_ids.append(directories[path].id)
            return directories[path]

        def nearest_manifest(path: str) -> str | None:
            if path in nearest:
                return nearest[path]
            manifest = posixpath.join(path, "package.json") if path else "package.json"
            found = None
            if os.path.isfile(os.path.join(context.base_path, manifest)):
                manifests[path] = self._read_package(manifest, path, context)
                found = path
            elif path and posixpath.basename(path) != "node_modules":
                found = nearest_manifest(posixpath.dirname(path))
            nearest[path] = found
            return found

        def package_for(path: str) -> TypeScriptPackage | None:
            if path in packages:
                return packages[path]
            owner = None
            outermost = None
            current = nearest_manifest(path)
            while current is not None:
                outermost = current
                if manifests[current].name:
                    owner = manifests[current]
                    break
                if not current or posixpath.basename(current) == "node_modules":
                    break
                current = nearest_manifest(posixpath.dirname(current))
            if owner is None and outermost is not None:
                owner = manifests[outermost]
            packages[path] = owner
            return owner

        for module in sorted(nodes, key=lambda m: m.path):
            if not isinstance(module, TypeScriptModule):
                continue
            parent = posixpath.dirname(module.path)
            if parent:
                directory = directory_for(parent)
                module.parent_id = directory.id
                directory.module_ids.append(module.id)
                if module.fqn == parent:
                    directory.index_module_ids.append(module.id)
            package = package_for(parent)
            if package is not None:
                package.module_ids.append(module.id)

        for path, directory in directories.items():
            package = package_for(path)
            if package is not None:
                directory.package_id = package.id
                if posixpath.dirname(package.path) == path:
                    package.directory_id = directory.id

        owners = {id(p) for p in packages.values() if p is not None}
        for path, manifest in manifests.items():
            if id(manifest) not in owners and path in directories:
                scope = directories[path]
                scope.manifest_path = manifest.path
                scope.manifest_is_valid = manifest.is_valid
                scope.module_type = manifest.module_type
                scope.types = manifest.types
                scope.typings = manifest.typings
                scope.main = manifest.main
                scope.exports = manifest.exports

        found = sorted(
            {id(p): p for p in packages.values() if p is not None}.values(),
            key=lambda p: p.path,
        )
        for directory in directories.values():
            directory.subdirectory_ids.sort()
            directory.module_ids.sort()
            directory.index_module_ids.sort()
            context.entity_registry.add(directory)
        for package in found:
            package.module_ids.sort()
            context.entity_registry.add(package)

        top_level = sorted(
            (d for d in directories.values() if d.parent_id is None),
            key=lambda d: d.path,
        )
        return [*top_level, *found]

    @staticmethod
    def _read_package(
        manifest: str, directory: str, context: Context
    ) -> TypeScriptPackage:
        try:
            with open(os.path.join(context.base_path, manifest), "rb") as f:
                data = json.loads(f.read().decode("utf-8-sig"))
        except (OSError, UnicodeDecodeError, ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            return TypeScriptPackage(
                path=manifest,
                fqn=directory or ".",
                is_valid=False,
                source_root_id=context.source_root_id,
            )

        def text(key: str) -> str | None:
            value = data.get(key)
            return value if isinstance(value, str) else None

        name = text("name")
        return TypeScriptPackage(
            path=manifest,
            fqn=name or directory or ".",
            name=name,
            version=text("version"),
            module_type=text("type"),
            types=text("types"),
            typings=text("typings"),
            main=text("main"),
            exports=data.get("exports"),
            source_root_id=context.source_root_id,
        )
