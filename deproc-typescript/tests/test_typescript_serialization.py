import dataclasses
import json

import pytest
from deproc.core.context import Context
from deproc.plugins.typescript import TypeScriptLinker, TypeScriptSourceParser
from deproc.plugins.typescript.linker.models import TypeScriptPackage
from deproc.plugins.typescript.parser.models import TypeScriptModule
from deproc.plugins.typescript.utils.serialization import (
    TYPE_TO_CLASS,
    entity_to_record,
    record_to_entity,
)

SAMPLE = """/** Invoice docs */
@sealed
export class Invoice<T> extends Base<T> implements Payable {
  private readonly id: string = "x";
  constructor(public amount: number) {}
  /** total docs */
  async total(rate?: number): Promise<number> { return 1; }
}
export interface Shape extends Base { area(): number; name?: string; }
export enum Color { Red = 1, Blue }
export type Pair<A> = [A, A];
export namespace Acme.Billing { export const tag = 1; }
declare module "acme-legacy" { export function legacy(): void; }
export function sum(a: number): number;
let x = 1, y: string;
import def, { a as b, type C } from "./d";
import fs = require("fs");
export { x as ex };
export * from "./a";
export default 42;
"""


@pytest.fixture
def entities(tmp_path):
    path = tmp_path / "src" / "invoice.ts"
    path.parent.mkdir()
    path.write_text(SAMPLE)
    ctx = Context(base_path=str(tmp_path))
    ctx.source_root_id = "root-a"
    (tmp_path / "package.json").write_text(
        '{"name": "acme-app", "type": "module", "exports": {".": "./src/invoice.js"}}'
    )
    module = TypeScriptSourceParser().parse_file(str(path), ctx)
    TypeScriptLinker().link_files([module], ctx)
    return list(ctx.entity_registry.values())


def _comparable(entity):
    values = dataclasses.asdict(entity)
    if isinstance(entity, TypeScriptModule):
        values["source"] = ""
    return values


def test_every_entity_type_round_trips(entities):
    seen = set()
    for entity in entities:
        record = entity_to_record(entity, language="typescript")
        assert record is not None, type(entity).__name__
        assert record["id"] == entity.id
        assert record["language"] == "typescript"
        assert record["parent_id"] == entity.parent_id
        json.loads(record["metadata_json"])
        restored = record_to_entity(record)
        assert type(restored) is type(entity)
        assert _comparable(restored) == _comparable(entity), type(entity).__name__
        seen.add(type(entity))
    assert seen == set(TYPE_TO_CLASS.values())


def test_record_fields_follow_the_shared_conventions(entities):
    by_type = {}
    for entity in entities:
        record = entity_to_record(entity)
        by_type.setdefault(record["type"], []).append(record)
    module = by_type["TYPESCRIPT_MODULE"][0]
    assert module["full_path"] == "src/invoice"
    assert module["name"] == "invoice"
    module_meta = json.loads(module["metadata_json"])
    assert module_meta["path"] == "src/invoice.ts"
    assert module_meta["source_root_id"] == "root-a"
    assert module_meta["module_kind"] == "esm"

    (cls,) = by_type["CLASS"]
    assert (cls["name"], cls["full_path"]) == ("Invoice", "src/invoice.Invoice")
    meta = json.loads(cls["metadata_json"])
    assert meta["fqn"] == "src/invoice.Invoice"
    assert meta["lineno"] == 3
    assert meta["docstring_lineno"] == 1
    assert meta["docstring_end_lineno"] == 1
    assert meta["extends"] == "Base"
    assert meta["implements"] == ["Payable"]
    assert meta["annotations"] == ["sealed"]

    total = next(r for r in by_type["METHOD"] if r["name"] == "total")
    total_meta = json.loads(total["metadata_json"])
    assert total["full_path"] == "src/invoice.Invoice.total"
    assert total_meta["source_id"] == module["id"]
    assert total_meta["docstring_lineno"] == 6
    assert "signature_lineno" in total_meta
    assert "arguments_lineno" in total_meta
    assert "return_type_lineno" in total_meta

    (package,) = by_type["NPM_PACKAGE"]
    assert (package["name"], package["full_path"]) == ("acme-app", "acme-app")
    assert json.loads(package["metadata_json"])["exports"] == {".": "./src/invoice.js"}
    (directory,) = by_type["TYPESCRIPT_DIRECTORY"]
    assert (directory["name"], directory["full_path"]) == ("src", "src")

    names = {(r["type"], r["full_path"]) for rs in by_type.values() for r in rs}
    assert ("PROPERTY", "src/invoice.Invoice.amount") in names
    assert ("VARIABLE", "src/invoice.x") in names
    assert ("ENUM_MEMBER", "src/invoice.Color.Red") in names
    assert ("NAMESPACE", "acme-legacy") in names
    assert ("IMPORT", "src/invoice.b") in names
    assert ("EXPORT", "src/invoice.ex") in names
    assert ("EXPORT", "src/invoice.*") in names


def test_language_follows_the_argument(entities):
    record = entity_to_record(entities[0], language="javascript")
    assert record["language"] == "javascript"


def test_unknown_record_type_is_ignored():
    assert record_to_entity({"type": "NOPE", "metadata_json": "{}"}) is None


def test_accepts_the_shared_plugin_keywords(entities):
    record = entity_to_record(entities[0], module_exports={}, registry=None)
    assert record is not None


def test_exports_map_round_trips_verbatim(tmp_path):
    exports = {"lineno": "./index.js", "default": "./index.js"}
    (tmp_path / "package.json").write_text(
        json.dumps({"name": "acme", "exports": exports})
    )
    (tmp_path / "a.ts").write_text("export {};\n")
    ctx = Context(base_path=str(tmp_path))
    module = TypeScriptSourceParser().parse_file(str(tmp_path / "a.ts"), ctx)
    (package,) = [
        e
        for e in TypeScriptLinker().link_files([module], ctx)
        if isinstance(e, TypeScriptPackage)
    ]
    record = entity_to_record(package)
    assert record is not None
    restored = record_to_entity(record)
    assert restored is not None and restored.exports == exports
