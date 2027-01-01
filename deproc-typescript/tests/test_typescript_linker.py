import json

from deproc.core.context import Context
from deproc.plugins.typescript import TypeScriptLinker, TypeScriptSourceParser
from deproc.plugins.typescript.linker.models import (
    TypeScriptDirectory,
    TypeScriptPackage,
)
from deproc.plugins.typescript.utils.serialization import (
    entity_to_record,
    record_to_entity,
)


def _write(root, files):
    for relative_path, content in files.items():
        path = root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content))


def _link(root, files, source_root_id=None, parse=None):
    _write(root, files)
    ctx = Context(base_path=str(root))
    ctx.source_root_id = source_root_id
    parser = TypeScriptSourceParser()
    modules = [
        parser.parse_file(str(root / path), ctx)
        for path in sorted(files)
        if (parse or (lambda p: not p.endswith(".json")))(path)
    ]
    roots = TypeScriptLinker().link_files(modules, ctx)
    return ctx, modules, roots


def _of(ctx, cls):
    return {e.fqn: e for e in ctx.entity_registry.values() if type(e) is cls}


def _module(modules, path):
    return next(m for m in modules if m.path == path)


def test_directory_tree(tmp_path):
    files = {
        "src/billing/invoice.ts": "export class Invoice {}\n",
        "src/billing/index.ts": "export * from './invoice';\n",
        "src/app.ts": "export const app = 1;\n",
        "lib/util.js": "exports.u = 1;\n",
        "main.ts": "export {};\n",
    }
    ctx, modules, roots = _link(tmp_path, files)
    dirs = _of(ctx, TypeScriptDirectory)
    assert set(dirs) == {"src", "src/billing", "lib"}
    assert dirs["src/billing"].parent_id == dirs["src"].id
    assert dirs["src"].parent_id is None
    assert dirs["src"].subdirectory_ids == [dirs["src/billing"].id]
    assert dirs["src"].name == "src"
    assert dirs["src/billing"].name == "billing"
    assert sorted(dirs["src/billing"].module_ids) == sorted(
        [
            _module(modules, "src/billing/invoice.ts").id,
            _module(modules, "src/billing/index.ts").id,
        ]
    )
    assert dirs["src/billing"].index_module_ids == [
        _module(modules, "src/billing/index.ts").id
    ]
    assert dirs["src"].module_ids == [_module(modules, "src/app.ts").id]
    assert [r.fqn for r in roots if isinstance(r, TypeScriptDirectory)] == [
        "lib",
        "src",
    ]
    assert not any(
        d.module_ids == [_module(modules, "main.ts").id] for d in dirs.values()
    )


def test_packages_own_their_modules(tmp_path):
    files = {
        "package.json": {"name": "acme-app", "version": "1.0.0", "type": "module"},
        "src/app.ts": "export {};\n",
        "node_modules/acme-billing/package.json": {
            "name": "acme-billing",
            "version": "2.1.0",
            "types": "lib/index.d.ts",
            "main": "lib/index.js",
            "exports": {
                ".": {"types": "./lib/index.d.ts", "default": "./lib/index.js"}
            },
        },
        "node_modules/acme-billing/lib/index.d.ts": "export declare const bill: number;\n",
        "node_modules/@acme/shipping/package.json": {
            "name": "@acme/shipping",
            "typings": "t.d.ts",
        },
        "node_modules/@acme/shipping/t.d.ts": "export declare const ship: number;\n",
    }
    ctx, modules, roots = _link(tmp_path, files)
    packages = _of(ctx, TypeScriptPackage)
    assert set(packages) == {"acme-app", "acme-billing", "@acme/shipping"}
    app = packages["acme-app"]
    assert (app.path, app.version, app.module_type) == (
        "package.json",
        "1.0.0",
        "module",
    )
    assert app.module_ids == [_module(modules, "src/app.ts").id]
    billing = packages["acme-billing"]
    assert billing.path == "node_modules/acme-billing/package.json"
    assert (billing.types, billing.main) == ("lib/index.d.ts", "lib/index.js")
    assert billing.exports == {
        ".": {"types": "./lib/index.d.ts", "default": "./lib/index.js"}
    }
    assert billing.module_ids == [
        _module(modules, "node_modules/acme-billing/lib/index.d.ts").id
    ]
    assert packages["@acme/shipping"].typings == "t.d.ts"
    dirs = _of(ctx, TypeScriptDirectory)
    assert dirs["node_modules/acme-billing"].package_id == billing.id
    assert dirs["node_modules/acme-billing/lib"].package_id == billing.id
    assert billing.directory_id == dirs["node_modules/acme-billing"].id
    assert dirs["src"].package_id == app.id
    assert app.directory_id is None
    assert {p.fqn for p in roots if isinstance(p, TypeScriptPackage)} == set(packages)


def test_node_modules_contents_do_not_belong_to_the_project_package(tmp_path):
    files = {
        "package.json": {"name": "acme-app"},
        "node_modules/loose.d.ts": "export {};\n",
        "node_modules/@acme/bare.d.ts": "export {};\n",
    }
    ctx, _, _ = _link(tmp_path, files)
    assert _of(ctx, TypeScriptPackage) == {}
    dirs = _of(ctx, TypeScriptDirectory)
    assert dirs["node_modules"].package_id is None
    assert dirs["node_modules/@acme"].package_id is None


def test_invalid_package_json_is_recorded_without_raising(tmp_path):
    files = {"package.json": "{ not json", "a.ts": "export {};\n"}
    ctx, modules, _ = _link(tmp_path, files)
    (package,) = _of(ctx, TypeScriptPackage).values()
    assert not package.is_valid
    assert package.name is None
    assert package.fqn == "."
    assert package.module_ids == [modules[0].id]


def test_unnamed_package_uses_its_directory(tmp_path):
    files = {"tools/package.json": {"private": True}, "tools/run.ts": "export {};\n"}
    ctx, _, _ = _link(tmp_path, files)
    (package,) = _of(ctx, TypeScriptPackage).values()
    assert (package.fqn, package.name, package.is_valid) == ("tools", None, True)


def test_only_package_json_files_above_given_modules_are_read(tmp_path):
    files = {
        "other/package.json": {"name": "unrelated"},
        "src/a.ts": "export {};\n",
    }
    ctx, _, _ = _link(tmp_path, files)
    assert _of(ctx, TypeScriptPackage) == {}


def test_ids_are_deterministic_root_scoped_and_distinct(tmp_path):
    files = {
        "node_modules/acme/package.json": {"name": "acme"},
        "node_modules/acme/i.d.ts": "",
    }
    first, _, _ = _link(tmp_path / "one", files)
    second, _, _ = _link(tmp_path / "one", files)
    other, _, _ = _link(tmp_path / "one", files, source_root_id="root-b")
    ids = lambda ctx: {e.id for e in ctx.entity_registry.values()}  # noqa: E731
    assert ids(first) == ids(second)
    assert ids(first).isdisjoint(ids(other))
    package = _of(first, TypeScriptPackage)["acme"]
    directory = _of(first, TypeScriptDirectory)["node_modules/acme"]
    assert package.id != directory.id


def test_too_deeply_nested_package_json_is_invalid(tmp_path):
    files = {"package.json": "[" * 100_000 + "]" * 100_000, "a.ts": "export {};\n"}
    ctx, _, _ = _link(tmp_path, files)
    (package,) = _of(ctx, TypeScriptPackage).values()
    assert not package.is_valid


def test_package_json_with_a_byte_order_mark_is_read(tmp_path):
    (tmp_path / "package.json").write_bytes(
        b'\xef\xbb\xbf{"name": "acme", "types": "./a.d.ts"}'
    )
    ctx, _, _ = _link(tmp_path, {"a.ts": "export {};\n"})
    (package,) = _of(ctx, TypeScriptPackage).values()
    assert (package.is_valid, package.name, package.types) == (True, "acme", "./a.d.ts")


def test_modules_point_to_their_directory(tmp_path):
    files = {"src/billing/invoice.ts": "export {};\n", "main.ts": "export {};\n"}
    ctx, modules, _ = _link(tmp_path, files)
    dirs = _of(ctx, TypeScriptDirectory)
    assert (
        _module(modules, "src/billing/invoice.ts").parent_id == dirs["src/billing"].id
    )
    assert _module(modules, "main.ts").parent_id is None


def test_only_directory_index_files_are_index_modules(tmp_path):
    files = {"src/a/index.ts": "export {};\n", "src/b/index.mts": "export {};\n"}
    ctx, modules, _ = _link(tmp_path, files)
    dirs = _of(ctx, TypeScriptDirectory)
    assert dirs["src/a"].index_module_ids == [_module(modules, "src/a/index.ts").id]
    assert dirs["src/b"].index_module_ids == []


def test_nameless_manifests_inside_a_package_are_format_scopes(tmp_path):
    files = {
        "node_modules/acme/package.json": {"name": "acme"},
        "node_modules/acme/dist/esm/package.json": {"type": "module"},
        "node_modules/acme/dist/esm/index.js": "export const a = 1;\n",
        "node_modules/acme/dist/cjs/package.json": {"sideEffects": False},
        "node_modules/acme/dist/cjs/index.js": "exports.a = 1;\n",
    }
    ctx, modules, _ = _link(tmp_path, files)
    (package,) = _of(ctx, TypeScriptPackage).values()
    assert package.name == "acme"
    assert sorted(package.module_ids) == sorted(m.id for m in modules)
    dirs = _of(ctx, TypeScriptDirectory)
    esm, cjs = dirs["node_modules/acme/dist/esm"], dirs["node_modules/acme/dist/cjs"]
    assert (esm.manifest_path, esm.module_type) == (
        "node_modules/acme/dist/esm/package.json",
        "module",
    )
    assert (cjs.manifest_path, cjs.module_type) == (
        "node_modules/acme/dist/cjs/package.json",
        None,
    )
    assert esm.package_id == cjs.package_id == package.id
    assert dirs["node_modules/acme"].manifest_path is None


def test_a_nameless_dependency_is_not_attributed_to_the_project(tmp_path):
    files = {
        "package.json": {"name": "acme-app"},
        "node_modules/acme/package.json": {"type": "module"},
        "node_modules/acme/i.js": "export {};\n",
    }
    ctx, modules, _ = _link(tmp_path, files)
    packages = _of(ctx, TypeScriptPackage)
    assert list(packages) == ["node_modules/acme"]
    assert packages["node_modules/acme"].module_ids == [modules[0].id]


def test_the_outermost_nameless_manifest_owns_the_package(tmp_path):
    files = {
        "pkgs/package.json": {"private": True},
        "pkgs/sub/package.json": {"private": True},
        "pkgs/sub/a.ts": "export {};\n",
    }
    ctx, modules, _ = _link(tmp_path, files)
    packages = _of(ctx, TypeScriptPackage)
    assert sorted(packages) == ["pkgs"]
    assert packages["pkgs"].module_ids == [modules[0].id]
    dirs = _of(ctx, TypeScriptDirectory)
    assert dirs["pkgs/sub"].manifest_path == "pkgs/sub/package.json"
    assert dirs["pkgs"].manifest_path is None
    assert dirs["pkgs/sub"].package_id == dirs["pkgs"].package_id == packages["pkgs"].id


def test_a_nameless_app_with_a_commonjs_folder_is_one_package(tmp_path):
    files = {
        "package.json": {"private": True, "type": "module"},
        "scripts/package.json": {"type": "commonjs"},
        "scripts/build.js": "exports.run = 1;\n",
        "src/main.js": "export {};\n",
    }
    ctx, modules, _ = _link(tmp_path, files)
    (package,) = _of(ctx, TypeScriptPackage).values()
    assert (package.fqn, package.module_type) == (".", "module")
    assert sorted(package.module_ids) == sorted(m.id for m in modules)
    scripts = _of(ctx, TypeScriptDirectory)["scripts"]
    assert (scripts.manifest_path, scripts.module_type) == (
        "scripts/package.json",
        "commonjs",
    )


def test_a_nameless_dependency_keeps_its_nested_scopes(tmp_path):
    files = {
        "node_modules/acme/package.json": {"version": "1.0.0"},
        "node_modules/acme/lib/i.js": "exports.a = 1;\n",
        "node_modules/acme/dist/esm/package.json": {"type": "module"},
        "node_modules/acme/dist/esm/i.js": "export const a = 1;\n",
    }
    ctx, modules, _ = _link(tmp_path, files)
    (package,) = _of(ctx, TypeScriptPackage).values()
    assert (package.fqn, package.version) == ("node_modules/acme", "1.0.0")
    assert sorted(package.module_ids) == sorted(m.id for m in modules)
    esm = _of(ctx, TypeScriptDirectory)["node_modules/acme/dist/esm"]
    assert esm.module_type == "module"


def test_format_scopes_keep_their_entry_points(tmp_path):
    files = {
        "node_modules/acme/package.json": {"name": "acme"},
        "node_modules/acme/utils/package.json": {
            "main": "./index.js",
            "types": "./index.d.ts",
            "typings": "./typings.d.ts",
            "exports": {".": "./index.js", "lineno": "./x.js"},
        },
        "node_modules/acme/utils/index.d.ts": "export declare const u: string;\n",
    }
    ctx, _, _ = _link(tmp_path, files)
    utils = _of(ctx, TypeScriptDirectory)["node_modules/acme/utils"]
    assert (utils.main, utils.types, utils.typings, utils.exports) == (
        "./index.js",
        "./index.d.ts",
        "./typings.d.ts",
        {".": "./index.js", "lineno": "./x.js"},
    )
    assert utils.manifest_is_valid is True
    restored = record_to_entity(entity_to_record(utils))
    assert isinstance(restored, TypeScriptDirectory)
    assert (restored.exports, restored.main, restored.manifest_is_valid) == (
        {".": "./index.js", "lineno": "./x.js"},
        "./index.js",
        True,
    )


def test_an_invalid_format_scope_stays_observable(tmp_path):
    files = {
        "package.json": {"name": "acme-app"},
        "src/package.json": "{ not json",
        "src/a.js": "export {};\n",
    }
    ctx, modules, _ = _link(tmp_path, files)
    (package,) = _of(ctx, TypeScriptPackage).values()
    assert package.module_ids == [modules[0].id]
    src = _of(ctx, TypeScriptDirectory)["src"]
    assert (src.manifest_path, src.manifest_is_valid) == ("src/package.json", False)
    assert _of(ctx, TypeScriptDirectory)["src"].package_id == package.id
