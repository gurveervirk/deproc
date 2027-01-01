import pytest
from deproc.core.context import Context
from deproc.core.runtime.registries.entity.utils import entity_fqn
from deproc.plugins.typescript import TypeScriptSourceParser
from deproc.plugins.typescript.parser.main import module_fqn_for_path
from deproc.plugins.typescript.parser.models import (
    TypeScriptClass,
    TypeScriptEnum,
    TypeScriptEnumMember,
    TypeScriptExport,
    TypeScriptFunction,
    TypeScriptImport,
    TypeScriptInterface,
    TypeScriptModule,
    TypeScriptNamespace,
    TypeScriptProperty,
    TypeScriptTypeAlias,
    TypeScriptVariable,
)

parser = TypeScriptSourceParser()


def _parse(tmp_path, relative_path, content, source_root_id=None):
    path = tmp_path / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, str):
        content = content.encode()
    path.write_bytes(content)
    ctx = Context(base_path=str(tmp_path))
    ctx.source_root_id = source_root_id
    module = parser.parse_file(str(path), ctx)
    return module, ctx


def _of(ctx, cls):
    return [e for e in ctx.entity_registry.values() if type(e) is cls]


def _by_fqn(ctx, cls):
    return {entity_fqn(e): e for e in _of(ctx, cls)}


class TestModules:
    @pytest.mark.parametrize(
        ("relative_path", "fqn", "dialect", "is_declaration"),
        [
            ("src/billing/invoice.ts", "src/billing/invoice", "ts", False),
            ("src/billing/index.ts", "src/billing", "ts", False),
            ("index.ts", "index", "ts", False),
            ("src/invoice.service.ts", "src/invoice.service", "ts", False),
            ("types/acme.d.ts", "types/acme", "ts", True),
            ("types/acme.d.mts", "types/acme", "ts", True),
            ("src/App.tsx", "src/App", "tsx", False),
            ("lib/util.js", "lib/util", "js", False),
            ("lib/util.mjs", "lib/util", "js", False),
            ("lib/util.cjs", "lib/util", "js", False),
            ("lib/View.jsx", "lib/View", "jsx", False),
            ("@acme/billing/dist/index.d.ts", "@acme/billing/dist", "ts", True),
        ],
    )
    def test_module_identity(
        self, tmp_path, relative_path, fqn, dialect, is_declaration
    ):
        module, _ = _parse(tmp_path, relative_path, "export const a = 1;\n")
        assert isinstance(module, TypeScriptModule)
        assert module.fqn == fqn
        assert module.path == relative_path
        assert module.dialect == dialect
        assert module.is_declaration_file is is_declaration

    @pytest.mark.parametrize(
        ("relative_path", "content", "kind"),
        [
            ("a.ts", "export const a = 1;\n", "esm"),
            ("a.ts", 'import "./polyfill";\n', "esm"),
            ("a.ts", "const a = 1;\n", "script"),
            ("a.d.ts", 'declare module "acme" { export const a: number; }\n', "script"),
            ("a.ts", 'import fs = require("fs");\n', "cjs"),
            ("a.ts", "const a = 1;\nexport = a;\n", "cjs"),
            ("a.js", 'const fs = require("fs");\n', "cjs"),
            ("a.js", "module.exports = {};\n", "cjs"),
            ("a.js", "exports.f = 1;\n", "cjs"),
            ("a.mjs", "const a = 1;\n", "esm"),
            ("a.mts", "const a = 1;\n", "esm"),
            ("a.cjs", "const a = 1;\n", "cjs"),
            ("a.cts", "const a = 1;\n", "cjs"),
        ],
    )
    def test_module_kind(self, tmp_path, relative_path, content, kind):
        module, _ = _parse(tmp_path, relative_path, content)
        assert module.module_kind == kind

    def test_unsupported_extension(self, tmp_path):
        path = tmp_path / "a.py"
        path.write_text("x = 1\n")
        with pytest.raises(ValueError):
            parser.parse_file(str(path), Context(base_path=str(tmp_path)))

    def test_invalid_utf8_is_replaced(self, tmp_path):
        module, ctx = _parse(tmp_path, "a.ts", b'export const caf = "caf\xe9";\n')
        assert "caf\ufffd" in module.source
        assert "a.caf" in _by_fqn(ctx, TypeScriptVariable)

    def test_ids_are_deterministic_and_root_scoped(self, tmp_path):
        content = "export class A { m() {} }\n"
        first, first_ctx = _parse(tmp_path, "a.ts", content)
        second, second_ctx = _parse(tmp_path, "a.ts", content)
        other, _ = _parse(tmp_path, "a.ts", content, source_root_id="root-b")
        assert first.id == second.id
        assert {e.id for e in first_ctx.entity_registry.values()} == {
            e.id for e in second_ctx.entity_registry.values()
        }
        assert other.id != first.id


class TestDeclarations:
    def test_class(self, tmp_path):
        content = (
            "/** Invoice docs */\n"
            "@sealed\n"
            "export class Invoice<T, U> extends Base<T> implements Payable, acme.Printable {\n"
            '  private readonly id: string = "x";\n'
            "  static count = 0;\n"
            "  #secret = 1;\n"
            "  tag?: string;\n"
            "  constructor(public amount: number, readonly currency: string, plain: number) { super(); }\n"
            "  /** total docs */\n"
            "  total(rate?: number): number { return 1; }\n"
            '  get label(): string { return ""; }\n'
            "  set label(value: string) {}\n"
            "  static async *items() {}\n"
            "}\n"
        )
        module, ctx = _parse(tmp_path, "src/invoice.ts", content)
        cls = _by_fqn(ctx, TypeScriptClass)["src/invoice.Invoice"]
        assert cls.name == "Invoice"
        assert cls.parent_id == module.id
        assert cls.extends == "Base"
        assert cls.implements == ["Payable", "acme.Printable"]
        assert cls.type_parameters == ["T", "U"]
        assert [a.name for a in cls.annotations] == ["sealed"]
        assert cls.docstring_range is not None
        assert cls.docstring_range.lineno == 1
        assert module.type_ids == [cls.id]

        props = _by_fqn(ctx, TypeScriptProperty)
        assert set(props) == {
            "src/invoice.Invoice.id",
            "src/invoice.Invoice.count",
            "src/invoice.Invoice.#secret",
            "src/invoice.Invoice.tag",
            "src/invoice.Invoice.amount",
            "src/invoice.Invoice.currency",
        }
        assert props["src/invoice.Invoice.id"].visibility == "private"
        assert props["src/invoice.Invoice.id"].is_readonly
        assert props["src/invoice.Invoice.count"].is_static
        assert props["src/invoice.Invoice.#secret"].visibility == "private"
        assert props["src/invoice.Invoice.tag"].is_optional
        assert props["src/invoice.Invoice.amount"].visibility == "public"
        assert props["src/invoice.Invoice.currency"].is_readonly
        assert sorted(cls.property_ids) == sorted(p.id for p in props.values())

        methods = [e for e in _of(ctx, TypeScriptFunction) if e.parent_id == cls.id]
        by_type = {}
        for m in methods:
            by_type.setdefault(m.type, []).append(m.name)
        assert by_type == {
            "CONSTRUCTOR": ["constructor"],
            "METHOD": ["total", "items"],
            "GETTER": ["label"],
            "SETTER": ["label"],
        }
        total = next(m for m in methods if m.name == "total")
        assert total.fqn == "src/invoice.Invoice.total"
        assert total.docstring_range is not None
        assert total.signature is not None
        assert total.signature.return_type_range is not None
        items = next(m for m in methods if m.name == "items")
        assert items.is_static and items.is_async and items.is_generator

    def test_abstract_class_and_members(self, tmp_path):
        content = (
            "export abstract class Shape {\n"
            "  abstract area(): number;\n"
            "  abstract readonly sides: number;\n"
            "}\n"
        )
        _, ctx = _parse(tmp_path, "shape.ts", content)
        cls = _by_fqn(ctx, TypeScriptClass)["shape.Shape"]
        assert cls.is_abstract
        area = _by_fqn(ctx, TypeScriptFunction)["shape.Shape.area"]
        assert area.is_abstract
        sides = _by_fqn(ctx, TypeScriptProperty)["shape.Shape.sides"]
        assert sides.is_abstract and sides.is_readonly

    def test_javascript_class(self, tmp_path):
        content = "class A extends B { #p = 1; static s = 2; m() {} }\n"
        _, ctx = _parse(tmp_path, "a.js", content)
        cls = _by_fqn(ctx, TypeScriptClass)["a.A"]
        assert cls.extends == "B"
        assert set(_by_fqn(ctx, TypeScriptProperty)) == {"a.A.#p", "a.A.s"}
        assert set(_by_fqn(ctx, TypeScriptFunction)) == {"a.A.m"}

    def test_interface(self, tmp_path):
        content = (
            "export interface Shape<T> extends Base<number>, acme.Named {\n"
            "  area(): number;\n"
            "  readonly name?: string;\n"
            "}\n"
        )
        _, ctx = _parse(tmp_path, "shape.ts", content)
        iface = _by_fqn(ctx, TypeScriptInterface)["shape.Shape"]
        assert iface.extends == ["Base", "acme.Named"]
        assert iface.type_parameters == ["T"]
        assert set(_by_fqn(ctx, TypeScriptFunction)) == {"shape.Shape.area"}
        name = _by_fqn(ctx, TypeScriptProperty)["shape.Shape.name"]
        assert name.is_optional and name.is_readonly

    def test_enum(self, tmp_path):
        content = "export enum Color { Red = 1, Blue }\nexport const enum Flag { A }\n"
        _, ctx = _parse(tmp_path, "color.ts", content)
        enums = _by_fqn(ctx, TypeScriptEnum)
        assert not enums["color.Color"].is_const
        assert enums["color.Flag"].is_const
        members = _by_fqn(ctx, TypeScriptEnumMember)
        assert set(members) == {"color.Color.Red", "color.Color.Blue", "color.Flag.A"}
        assert members["color.Color.Red"].value_range is not None
        assert members["color.Color.Blue"].value_range is None
        assert enums["color.Color"].member_ids == [
            members["color.Color.Red"].id,
            members["color.Color.Blue"].id,
        ]

    def test_type_alias(self, tmp_path):
        _, ctx = _parse(tmp_path, "pair.ts", "export type Pair<A> = [A, A];\n")
        alias = _by_fqn(ctx, TypeScriptTypeAlias)["pair.Pair"]
        assert alias.type_parameters == ["A"]
        assert alias.value_range is not None

    def test_namespaces(self, tmp_path):
        content = (
            "export namespace Acme.Billing { export const tag = 1; export function f() {} }\n"
            'declare module "acme-legacy" { export function legacy(): void; }\n'
        )
        module, ctx = _parse(tmp_path, "ns.d.ts", content)
        spaces = _by_fqn(ctx, TypeScriptNamespace)
        assert set(spaces) == {"ns.Acme", "ns.Acme.Billing", "acme-legacy"}
        assert spaces["ns.Acme.Billing"].parent_id == spaces["ns.Acme"].id
        assert spaces["ns.Acme"].inner_type_ids == [spaces["ns.Acme.Billing"].id]
        assert spaces["acme-legacy"].is_ambient_module
        assert spaces["acme-legacy"].parent_id == module.id
        assert "ns.Acme.Billing.tag" in _by_fqn(ctx, TypeScriptVariable)
        functions = {f.fqn: f for f in _of(ctx, TypeScriptFunction)}
        assert (
            functions["ns.Acme.Billing.f"].id in spaces["ns.Acme.Billing"].function_ids
        )
        assert not functions["acme-legacy.legacy"].has_body

    def test_function_overloads_and_default(self, tmp_path):
        content = (
            "export function sum(a: number, b: number): number;\n"
            "export function sum(a: any, b: any) { return a + b; }\n"
            "export default function () {}\n"
            "export async function* gen() {}\n"
        )
        module, ctx = _parse(tmp_path, "sum.ts", content)
        sums = [f for f in _of(ctx, TypeScriptFunction) if f.fqn == "sum.sum"]
        assert sorted(f.has_body for f in sums) == [False, True]
        assert {f.fqn for f in _of(ctx, TypeScriptFunction)} == {
            "sum.sum",
            "sum.default",
            "sum.gen",
        }
        gen = next(f for f in _of(ctx, TypeScriptFunction) if f.fqn == "sum.gen")
        assert gen.is_async and gen.is_generator
        assert len(module.function_ids) == 4

    def test_variables_and_ambient_declarations(self, tmp_path):
        content = (
            "let x = 1, y: string;\n"
            "const { a, b: c } = obj;\n"
            "var [first, ...rest] = list;\n"
            "declare const k: number;\n"
            "declare function f(): void;\n"
        )
        module, ctx = _parse(tmp_path, "vars.ts", content)
        variables = _by_fqn(ctx, TypeScriptVariable)
        assert set(variables) == {
            "vars.x",
            "vars.y",
            "vars.a",
            "vars.c",
            "vars.first",
            "vars.rest",
            "vars.k",
        }
        assert variables["vars.x"].modifiers == ["let"]
        assert variables["vars.x"].value_range is not None
        assert variables["vars.y"].type_annotation is not None
        assert variables["vars.k"].is_ambient
        assert variables["vars.first"].modifiers == ["var"]
        assert _by_fqn(ctx, TypeScriptFunction)["vars.f"].is_ambient
        assert len(module.variable_ids) == 7


class TestImports:
    def test_import_forms(self, tmp_path):
        content = (
            'import def, { a as b, type C } from "./d";\n'
            'import * as all from "./e";\n'
            'import type { T } from "./f";\n'
            'import "./side-effect";\n'
            'import fs = require("fs");\n'
        )
        module, ctx = _parse(tmp_path, "src/a.ts", content)
        imports = [
            (
                i.import_kind,
                i.specifier,
                i.imported_name,
                i.local_name,
                i.is_type_only,
                i.fqn,
            )
            for i in _of(ctx, TypeScriptImport)
        ]
        assert sorted(imports, key=str) == sorted(
            [
                ("default", "./d", "default", "def", False, "src/a.def"),
                ("named", "./d", "a", "b", False, "src/a.b"),
                ("named", "./d", "C", "C", True, "src/a.C"),
                ("namespace", "./e", None, "all", False, "src/a.all"),
                ("named", "./f", "T", "T", True, "src/a.T"),
                ("side_effect", "./side-effect", None, None, False, None),
                ("import_equals", "fs", None, "fs", False, "src/a.fs"),
            ],
            key=str,
        )
        assert len(module.import_stmt_ids) == 7

    def test_commonjs_require(self, tmp_path):
        content = (
            'const fs = require("fs");\n'
            'const { a, b: c } = require("./x");\n'
            'require("./polyfill");\n'
        )
        _, ctx = _parse(tmp_path, "a.js", content)
        imports = sorted(
            (i.import_kind, i.specifier, i.imported_name, i.local_name)
            for i in _of(ctx, TypeScriptImport)
        )
        assert imports == sorted(
            [
                ("require", "fs", None, "fs"),
                ("require", "./x", "a", "a"),
                ("require", "./x", "b", "c"),
                ("side_effect", "./polyfill", None, None),
            ]
        )
        assert not _of(ctx, TypeScriptVariable)


class TestExports:
    def _exports(self, ctx):
        return sorted(
            (
                e.export_kind,
                e.exported_name,
                e.local_name,
                e.specifier,
                e.target_id is not None,
                e.is_type_only,
            )
            for e in _of(ctx, TypeScriptExport)
        )

    def test_esm_exports(self, tmp_path):
        content = (
            "export class A {}\n"
            "export default class {}\n"
            "let x = 1, y = 2;\n"
            "export { x as ex, y };\n"
            "export type { y as Y };\n"
            'export * from "./a";\n'
            'export * as ns from "./b";\n'
            'export { default as Thing, other } from "./c";\n'
            "export default x;\n"
        )
        module, ctx = _parse(tmp_path, "m.ts", content)
        assert self._exports(ctx) == sorted(
            [
                ("named", "A", "A", None, True, False),
                ("default", "default", "default", None, True, False),
                ("named", "ex", "x", None, False, False),
                ("named", "y", "y", None, False, False),
                ("named", "Y", "y", None, False, True),
                ("star", None, None, "./a", False, False),
                ("star_as", "ns", None, "./b", False, False),
                ("re_export", "Thing", "default", "./c", False, False),
                ("re_export", "other", "other", "./c", False, False),
                ("default", "default", "x", None, False, False),
            ]
        )
        assert len(module.export_ids) == 10
        star = next(e for e in _of(ctx, TypeScriptExport) if e.export_kind == "star")
        assert star.fqn == "m.*"
        named = next(e for e in _of(ctx, TypeScriptExport) if e.exported_name == "ex")
        assert named.fqn == "m.ex"

    def test_export_equals_and_namespace_as(self, tmp_path):
        content = "declare class Invoice {}\nexport = Invoice;\nexport as namespace AcmeLib;\n"
        _, ctx = _parse(tmp_path, "lib.d.ts", content)
        assert self._exports(ctx) == sorted(
            [
                ("export_equals", "export=", "Invoice", None, False, False),
                ("namespace_as", "AcmeLib", None, None, False, False),
            ]
        )

    def test_default_expression(self, tmp_path):
        _, ctx = _parse(tmp_path, "d.ts", "export default 42;\n")
        (export,) = _of(ctx, TypeScriptExport)
        assert export.export_kind == "default"
        assert export.local_name is None
        assert export.value_range is not None

    def test_commonjs_exports(self, tmp_path):
        content = (
            "class A {}\n"
            "module.exports = { A, b: helper };\n"
            "module.exports.k = 1;\n"
            "exports.f = function () {};\n"
        )
        _, ctx = _parse(tmp_path, "a.js", content)
        assert self._exports(ctx) == sorted(
            [
                ("cjs_default", "export=", None, None, False, False),
                ("cjs_named", "A", "A", None, False, False),
                ("cjs_named", "b", "helper", None, False, False),
                ("cjs_named", "k", None, None, False, False),
                ("cjs_named", "f", None, None, True, False),
            ]
        )
        assert "a.f" in _by_fqn(ctx, TypeScriptFunction)


class TestJsx:
    @pytest.mark.parametrize("relative_path", ["App.tsx", "App.jsx"])
    def test_jsx_components(self, tmp_path, relative_path):
        content = "export const App = () => <div className={x}>{y}</div>;\nexport function View() { return <App/>; }\n"
        _, ctx = _parse(tmp_path, relative_path, content)
        assert "App.App" in _by_fqn(ctx, TypeScriptVariable)
        assert "App.View" in _by_fqn(ctx, TypeScriptFunction)


class TestAmbientAndDecorators:
    def test_declare_global(self, tmp_path):
        content = "export {};\ndeclare global { interface Window { acme: string } }\n"
        _, ctx = _parse(tmp_path, "globals.d.ts", content)
        spaces = _by_fqn(ctx, TypeScriptNamespace)
        assert set(spaces) == {"globals.global"}
        assert spaces["globals.global"].is_ambient
        assert "globals.global.Window" in _by_fqn(ctx, TypeScriptInterface)

    def test_call_decorators(self, tmp_path):
        content = (
            '@Component({ selector: "acme" })\n'
            "export class View {\n"
            "  @Input() name: string;\n"
            "  @HostListener('click') onClick() {}\n"
            "  @A() @B m() {}\n"
            "}\n"
        )
        _, ctx = _parse(tmp_path, "view.ts", content)
        assert [
            a.name for a in _by_fqn(ctx, TypeScriptClass)["view.View"].annotations
        ] == ["Component"]
        assert [
            a.name
            for a in _by_fqn(ctx, TypeScriptProperty)["view.View.name"].annotations
        ] == ["Input"]
        assert [
            a.name
            for a in _by_fqn(ctx, TypeScriptFunction)["view.View.onClick"].annotations
        ] == ["HostListener"]
        assert [
            a.name for a in _by_fqn(ctx, TypeScriptFunction)["view.View.m"].annotations
        ] == [
            "A",
            "B",
        ]


class TestReviewFindings:
    def test_each_name_of_an_exported_declaration_gets_its_own_export(self, tmp_path):
        content = (
            "export const a = 1, b = 2;\n"
            "export const { c, d } = obj;\n"
            "export declare const x: number, y: number;\n"
        )
        module, ctx = _parse(tmp_path, "m.ts", content)
        exports = _of(ctx, TypeScriptExport)
        assert sorted(e.exported_name for e in exports) == [
            "a",
            "b",
            "c",
            "d",
            "x",
            "y",
        ]
        assert len(set(module.export_ids)) == 6

    @pytest.mark.parametrize(
        ("content", "fqns"),
        [
            ("namespace A { export const x = 1; }\n", {"n.A"}),
            ("namespace A.B.C {}\n", {"n.A", "n.A.B", "n.A.B.C"}),
        ],
    )
    def test_namespace_without_export(self, tmp_path, content, fqns):
        _, ctx = _parse(tmp_path, "n.ts", content)
        assert set(_by_fqn(ctx, TypeScriptNamespace)) == fqns

    def test_namespace_without_export_keeps_its_members(self, tmp_path):
        _, ctx = _parse(tmp_path, "n.ts", "namespace A { export const x = 1; }\n")
        assert "n.A.x" in _by_fqn(ctx, TypeScriptVariable)

    def test_quoted_specifier_names(self, tmp_path):
        content = (
            "export { a as 'str name' } from './z';\n"
            "import { 'other name' as o } from './y';\n"
        )
        _, ctx = _parse(tmp_path, "g.ts", content)
        (export,) = _of(ctx, TypeScriptExport)
        assert export.exported_name == "str name"
        assert export.fqn == "g.str name"
        (imported,) = _of(ctx, TypeScriptImport)
        assert imported.imported_name == "other name"

    def test_quoted_commonjs_keys(self, tmp_path):
        _, ctx = _parse(tmp_path, "c.js", "module.exports = { 'a-b': x };\n")
        named = [e for e in _of(ctx, TypeScriptExport) if e.export_kind == "cjs_named"]
        assert [e.exported_name for e in named] == ["a-b"]

    def test_docstring_above_a_decorated_method(self, tmp_path):
        content = "class A {\n  /** doc */\n  @Dec()\n  m() {}\n}\n"
        _, ctx = _parse(tmp_path, "a.ts", content)
        method = _by_fqn(ctx, TypeScriptFunction)["a.A.m"]
        assert method.docstring_range is not None
        assert method.docstring_range.lineno == 2

    def test_class_assigned_to_module_exports(self, tmp_path):
        _, ctx = _parse(tmp_path, "e.js", "module.exports = class Foo { m() {} };\n")
        assert "e.Foo" in _by_fqn(ctx, TypeScriptClass)
        assert "e.Foo.m" in _by_fqn(ctx, TypeScriptFunction)
        (export,) = _of(ctx, TypeScriptExport)
        assert export.export_kind == "cjs_default"
        assert export.target_id == _by_fqn(ctx, TypeScriptClass)["e.Foo"].id

    def test_import_aliases(self, tmp_path):
        _, ctx = _parse(tmp_path, "f.ts", "import A = N.B;\nexport import C = N.D;\n")
        imports = sorted(
            (i.import_kind, i.local_name, i.specifier)
            for i in _of(ctx, TypeScriptImport)
        )
        assert imports == [("import_alias", "A", "N.B"), ("import_alias", "C", "N.D")]
        (export,) = _of(ctx, TypeScriptExport)
        assert (export.export_kind, export.exported_name) == ("named", "C")
        assert export.target_id is not None

    def test_syntax_error_keeps_what_can_be_recovered(self, tmp_path):
        content = "export class A {\n  m( {\n}\nexport function after() {}\nexport class B {}\n"
        module, ctx = _parse(tmp_path, "broken.ts", content)
        assert module.has_syntax_errors
        assert "broken.B" in _by_fqn(ctx, TypeScriptClass)

    def test_clean_file_has_no_syntax_errors(self, tmp_path):
        module, _ = _parse(tmp_path, "ok.ts", "export const a = 1;\n")
        assert not module.has_syntax_errors

    def test_commonjs_destructuring_forms(self, tmp_path):
        content = (
            "const [a] = require('x');\n"
            "const { b = 1, ...rest } = require('y');\n"
            "const { c: { d } } = require('z');\n"
        )
        _, ctx = _parse(tmp_path, "r.js", content)
        imports = sorted(
            (
                (i.specifier, i.imported_name, i.local_name)
                for i in _of(ctx, TypeScriptImport)
            ),
            key=str,
        )
        assert imports == sorted(
            [
                ("x", None, None),
                ("y", "b", "b"),
                ("y", None, "rest"),
                ("z", None, None),
            ],
            key=str,
        )
        assert {"r.a", "r.d"} <= set(_by_fqn(ctx, TypeScriptVariable))
        assert all("{" not in (i.local_name or "") for i in _of(ctx, TypeScriptImport))

    def test_escape_sequences_in_strings(self, tmp_path):
        content = "import x from './caf\\u00e9';\nenum E { 'a\\'b' }\n"
        _, ctx = _parse(tmp_path, "esc.ts", content)
        (imported,) = _of(ctx, TypeScriptImport)
        assert imported.specifier == "./caf\u00e9"
        assert "esc.E.a'b" in _by_fqn(ctx, TypeScriptEnumMember)

    def test_type_only_flags(self, tmp_path):
        content = (
            "export type * from './x';\n"
            "export type * as ns from './y';\n"
            "import type X = require('x');\n"
        )
        _, ctx = _parse(tmp_path, "t.ts", content)
        assert all(e.is_type_only for e in _of(ctx, TypeScriptExport))
        assert len(_of(ctx, TypeScriptExport)) == 2
        (imported,) = _of(ctx, TypeScriptImport)
        assert imported.is_type_only

    def test_type_star_export_is_not_a_syntax_error(self, tmp_path):
        module, _ = _parse(tmp_path, "t.ts", "export type * from './x';\n")
        assert not module.has_syntax_errors


class TestCodeRabbitFindings:
    def test_quoted_member_names(self, tmp_path):
        content = "class A {\n  'a-b': number;\n  \"m\"() {}\n}\ninterface I { 'c-d': string; \"n\"(): void; }\n"
        _, ctx = _parse(tmp_path, "q.ts", content)
        assert {"q.A.a-b", "q.I.c-d"} <= set(_by_fqn(ctx, TypeScriptProperty))
        assert {"q.A.m", "q.I.n"} <= set(_by_fqn(ctx, TypeScriptFunction))

    def test_exported_require_binding(self, tmp_path):
        content = (
            'export const fs = require("fs");\nexport const { a } = require("./x");\n'
        )
        module, ctx = _parse(tmp_path, "r.ts", content)
        exports = sorted(
            (e.exported_name, e.target_id is not None)
            for e in _of(ctx, TypeScriptExport)
        )
        assert exports == [("a", True), ("fs", True)]
        assert len(module.export_ids) == 2

    def test_signature_kinds(self, tmp_path):
        content = (
            "declare class C {\n  constructor();\n  get x(): number;\n  set x(v: number);\n"
            "  method?(): void;\n}\n"
            "interface I { get y(): number; set y(v: number); }\n"
        )
        _, ctx = _parse(tmp_path, "s.d.ts", content)
        kinds = sorted((f.fqn, f.type) for f in _of(ctx, TypeScriptFunction))
        assert kinds == sorted(
            [
                ("s.C.constructor", "CONSTRUCTOR"),
                ("s.C.x", "GETTER"),
                ("s.C.x", "SETTER"),
                ("s.C.method", "METHOD"),
                ("s.I.y", "GETTER"),
                ("s.I.y", "SETTER"),
            ]
        )
        method = next(f for f in _of(ctx, TypeScriptFunction) if f.fqn == "s.C.method")
        assert method.is_optional

    def test_namespace_name_with_spaces(self, tmp_path):
        _, ctx = _parse(tmp_path, "m.ts", "export namespace A . B {}\n")
        assert set(_by_fqn(ctx, TypeScriptNamespace)) == {"m.A", "m.A.B"}

    def test_module_exports_with_spaces(self, tmp_path):
        module, ctx = _parse(tmp_path, "a.js", "module . exports . name = 1;\n")
        assert module.module_kind == "cjs"
        assert [e.exported_name for e in _of(ctx, TypeScriptExport)] == ["name"]


class TestSecondReviewFindings:
    @pytest.mark.parametrize(
        ("content", "inner"),
        [
            ("declare namespace A { namespace B { function f(): void; } }\n", "a.A.B"),
            (
                "declare module 'acme' { namespace Inner { function g(): void; } }\n",
                "acme.Inner",
            ),
        ],
    )
    def test_namespaces_inside_ambient_contexts_stay_ambient(
        self, tmp_path, content, inner
    ):
        _, ctx = _parse(tmp_path, "a.d.ts", content)
        assert _by_fqn(ctx, TypeScriptNamespace)[inner].is_ambient
        assert all(f.is_ambient for f in _of(ctx, TypeScriptFunction))

    def test_commonjs_object_shorthand_methods(self, tmp_path):
        _, ctx = _parse(
            tmp_path, "c.js", "module.exports = { foo() {}, ...rest, bar };\n"
        )
        named = sorted(
            e.exported_name
            for e in _of(ctx, TypeScriptExport)
            if e.export_kind == "cjs_named"
        )
        assert named == ["bar", "foo"]

    def test_out_of_range_code_point_escape(self, tmp_path):
        _, ctx = _parse(tmp_path, "m.ts", "import x from '\\u{110000}';\n")
        (imported,) = _of(ctx, TypeScriptImport)
        assert imported.specifier == "\\u{110000}"

    def test_surrogate_pair_escape(self, tmp_path):
        _, ctx = _parse(tmp_path, "o.ts", "enum E { '\\uD83D\\uDE00' = 1 }\n")
        (member,) = _of(ctx, TypeScriptEnumMember)
        assert member.name == "\U0001f600"
        member.name.encode("utf-8")

    def test_syntax_error_deep_inside_nested_code(self, tmp_path):
        content = "var a = " + "[" * 500 + "1 +" + "]" * 500 + ";\n"
        module, _ = _parse(tmp_path, "deep.js", content)
        assert module.has_syntax_errors


class TestThirdReviewFindings:
    def test_every_require_call_records_an_import(self, tmp_path):
        content = (
            "module.exports = require('./lib');\n"
            "exports.x = require('./x');\n"
            "module.exports.y = { a: require('./a') };\n"
        )
        _, ctx = _parse(tmp_path, "a.js", content)
        assert sorted(i.specifier for i in _of(ctx, TypeScriptImport)) == [
            "./a",
            "./lib",
            "./x",
        ]
        default = next(
            e for e in _of(ctx, TypeScriptExport) if e.export_kind == "cjs_default"
        )
        assert default.specifier == "./lib"
        named = next(e for e in _of(ctx, TypeScriptExport) if e.exported_name == "x")
        assert named.specifier == "./x"

    def test_empty_import_clause_is_a_side_effect_import(self, tmp_path):
        _, ctx = _parse(
            tmp_path, "j.ts", "import {} from 'x';\nimport y = require('y');\n"
        )
        assert sorted(
            (i.import_kind, i.specifier) for i in _of(ctx, TypeScriptImport)
        ) == [
            ("import_equals", "y"),
            ("side_effect", "x"),
        ]


class TestFourthReviewFindings:
    @pytest.mark.parametrize(
        ("relative_path", "content"),
        [
            ("a.js", "module.exports = z;\n"),
            ("b.ts", "declare class Foo {}\nexport = Foo;\n"),
        ],
    )
    def test_whole_module_exports_do_not_share_the_star_name(
        self, tmp_path, relative_path, content
    ):
        module, ctx = _parse(tmp_path, relative_path, content)
        (export,) = _of(ctx, TypeScriptExport)
        assert export.exported_name == "export="
        assert export.fqn == f"{module.fqn}.export="

    @pytest.mark.parametrize(
        ("content", "specifier"),
        [
            ("const w = require('z').w;\n", "z"),
            ("const debug = require('debug')('acme');\n", "debug"),
            ("const Acme = require('acme_shipping').default;\n", "acme_shipping"),
        ],
    )
    def test_require_inside_an_initializer_records_an_import(
        self, tmp_path, content, specifier
    ):
        _, ctx = _parse(tmp_path, "j.js", content)
        assert [i.specifier for i in _of(ctx, TypeScriptImport)] == [specifier]
        assert len(_of(ctx, TypeScriptVariable)) == 1

    def test_comment_between_decorator_and_member(self, tmp_path):
        content = "class A {\n  @Get()\n  /** docs */\n  m() {}\n  @Input()\n  // note\n  p: string;\n}\n"
        _, ctx = _parse(tmp_path, "a.ts", content)
        assert [
            a.name for a in _by_fqn(ctx, TypeScriptFunction)["a.A.m"].annotations
        ] == ["Get"]
        assert [
            a.name for a in _by_fqn(ctx, TypeScriptProperty)["a.A.p"].annotations
        ] == ["Input"]

    @pytest.mark.parametrize(
        ("relative_path", "content", "fqn", "cls"),
        [
            ("n.ts", "/** ns doc */\nnamespace A {}\n", "n.A", TypeScriptNamespace),
            (
                "f.js",
                "/** fn */\nexports.f = function () {};\n",
                "f.f",
                TypeScriptFunction,
            ),
            (
                "k.js",
                "/** cls */\nmodule.exports = class K {};\n",
                "k.K",
                TypeScriptClass,
            ),
        ],
    )
    def test_docstrings_on_unexported_namespaces_and_commonjs_exports(
        self, tmp_path, relative_path, content, fqn, cls
    ):
        _, ctx = _parse(tmp_path, relative_path, content)
        entity = _by_fqn(ctx, cls)[fqn]
        assert entity.docstring_range is not None
        assert entity.docstring_range.lineno == 1


class TestCodeRabbitSecondRound:
    def test_type_keyword_exemption_is_limited_to_type_star_in_typescript(
        self, tmp_path
    ):
        module, _ = _parse(tmp_path, "a.js", "export type const a = 1;\n")
        assert module.has_syntax_errors

    def test_comments_inside_an_import_alias(self, tmp_path):
        _, ctx = _parse(tmp_path, "f.ts", "import /* a */ A /* c */ = N.B;\n")
        (imported,) = _of(ctx, TypeScriptImport)
        assert (imported.local_name, imported.specifier, imported.fqn) == (
            "A",
            "N.B",
            "f.A",
        )

    def test_type_only_empty_import_clause(self, tmp_path):
        _, ctx = _parse(
            tmp_path, "t.ts", 'import type {} from "x";\nimport {} from "y";\n'
        )
        flags = sorted(
            (i.specifier, i.is_type_only) for i in _of(ctx, TypeScriptImport)
        )
        assert flags == [("x", True), ("y", False)]

    def test_require_bound_as_a_parameter_is_not_a_dependency(self, tmp_path):
        content = (
            'module.exports = function (require) { require("x"); };\n'
            'exports.f = function (a = require("y")) { require("z"); };\n'
        )
        _, ctx = _parse(tmp_path, "u.js", content)
        assert sorted(i.specifier for i in _of(ctx, TypeScriptImport)) == ["y", "z"]


class TestFifthReviewFindings:
    def test_require_inside_other_top_level_expressions(self, tmp_path):
        content = (
            "require('dotenv').config();\n"
            "app.use(require('cors')());\n"
            "var a; a = require('a');\n"
            "global.b = require('b');\n"
            "(function(){ var m = require('m'); })();\n"
        )
        module, ctx = _parse(tmp_path, "s.js", content)
        assert sorted(i.specifier for i in _of(ctx, TypeScriptImport)) == [
            "a",
            "b",
            "cors",
            "dotenv",
            "m",
        ]
        assert module.module_kind == "cjs"

    def test_require_inside_blocks_and_function_declarations(self, tmp_path):
        content = (
            "let fsevents; try { fsevents = require('fsevents'); } catch {}\n"
            "if (process.env.X) { require('./dev'); }\n"
            "function lazy() { return require('./lazy'); }\n"
            "function factory(require) { require('./shadowed'); }\n"
        )
        _, ctx = _parse(tmp_path, "b.js", content)
        assert sorted(i.specifier for i in _of(ctx, TypeScriptImport)) == [
            "./dev",
            "./lazy",
            "fsevents",
        ]

    def test_relative_module_augmentation_names_the_augmented_module(self, tmp_path):
        content = "declare module './invoice' { interface Invoice { extra: string } }\n"
        _, ctx = _parse(tmp_path, "src/billing/ext.ts", content)
        (space,) = _of(ctx, TypeScriptNamespace)
        assert (space.name, space.fqn) == ("./invoice", "src/billing/invoice")
        assert "src/billing/invoice.Invoice" in _by_fqn(ctx, TypeScriptInterface)

    def test_export_import_require(self, tmp_path):
        module, ctx = _parse(tmp_path, "e.ts", "export import fs = require('fs');\n")
        (imported,) = _of(ctx, TypeScriptImport)
        assert (imported.import_kind, imported.specifier, imported.local_name) == (
            "import_equals",
            "fs",
            "fs",
        )
        (export,) = _of(ctx, TypeScriptExport)
        assert (export.exported_name, export.target_id) == ("fs", imported.id)
        assert not module.has_syntax_errors

    def test_export_equals_makes_the_module_commonjs(self, tmp_path):
        content = "import { Foo } from './foo';\ndeclare function acme(): Foo;\nexport = acme;\n"
        module, _ = _parse(tmp_path, "eq.d.ts", content)
        assert module.module_kind == "cjs"


@pytest.mark.parametrize(
    ("path", "fqn"),
    [
        ("src/billing/index.ts", "src/billing"),
        ("src/billing/index.tsx", "src/billing"),
        ("src/billing/index.d.ts", "src/billing"),
        ("src/billing/index.js", "src/billing"),
        ("src/billing/index.jsx", "src/billing"),
        ("src/billing/index.mts", "src/billing/index"),
        ("src/billing/index.cts", "src/billing/index"),
        ("src/billing/index.mjs", "src/billing/index"),
        ("src/billing/index.cjs", "src/billing/index"),
        ("src/billing/index.d.mts", "src/billing/index"),
        ("src/billing/index.d.cts", "src/billing/index"),
    ],
)
def test_only_directory_index_files_name_their_directory(path, fqn):
    assert module_fqn_for_path(path) == fqn


class TestSixthReviewFindings:
    def test_require_parameter_of_a_method_is_not_a_dependency(self, tmp_path):
        content = "class A { m(require) { return require('x'); } }\n"
        module, ctx = _parse(tmp_path, "m.js", content)
        assert _of(ctx, TypeScriptImport) == []
        assert module.module_kind == "script"

    def test_chained_commonjs_assignments_record_every_target(self, tmp_path):
        content = (
            "exports.b = exports.a = void 0;\nexports.f = exports.g = function () {};\n"
        )
        _, ctx = _parse(tmp_path, "c.js", content)
        exports = {e.exported_name: e for e in _of(ctx, TypeScriptExport)}
        assert sorted(exports) == ["a", "b", "f", "g"]
        assert exports["a"].value_range is not None
        (function,) = _of(ctx, TypeScriptFunction)
        assert exports["f"].target_id == exports["g"].target_id == function.id

    def test_module_exports_through_the_exports_alias(self, tmp_path):
        _, ctx = _parse(tmp_path, "d.js", "module.exports = exports = app;\n")
        (export,) = _of(ctx, TypeScriptExport)
        assert (export.export_kind, export.local_name) == ("cjs_default", "app")

    def test_defaults_after_a_require_parameter_are_shadowed(self, tmp_path):
        content = (
            "function f(require, x = require('virtual')) {}\n"
            "module.exports = function (require, y = require('v')) {};\n"
            "exports.g = function (z = require('real')) {};\n"
        )
        _, ctx = _parse(tmp_path, "p.js", content)
        assert [i.specifier for i in _of(ctx, TypeScriptImport)] == ["real"]

    @pytest.mark.parametrize(
        ("target", "fqn"),
        [
            ("./billing/index", "src/billing"),
            ("./billing", "src/billing"),
            ("./billing/index.js", "src/billing"),
            ("./billing/index.mjs", "src/billing/index"),
            ("./invoice.js", "src/invoice"),
        ],
    )
    def test_augmentation_targets_follow_directory_index_names(
        self, tmp_path, target, fqn
    ):
        content = f"declare module '{target}' {{ interface X {{}} }}\n"
        _, ctx = _parse(tmp_path, "src/app.d.ts", content)
        (space,) = _of(ctx, TypeScriptNamespace)
        assert space.fqn == fqn


class TestSeventhReviewFindings:
    def test_exports_alias_on_the_outside_of_a_chain(self, tmp_path):
        content = (
            "exports = module.exports = createApplication;\n"
            "function createApplication() {}\n"
        )
        module, ctx = _parse(tmp_path, "e.js", content)
        (export,) = _of(ctx, TypeScriptExport)
        assert (export.export_kind, export.local_name) == (
            "cjs_default",
            "createApplication",
        )
        assert module.module_kind == "cjs"

    def test_function_values_in_an_exported_object_are_declared(self, tmp_path):
        content = "module.exports = { foo: function () {}, baz: () => 1, bar() {} };\n"
        _, ctx = _parse(tmp_path, "o.js", content)
        functions = {f.name: f for f in _of(ctx, TypeScriptFunction)}
        assert sorted(functions) == ["bar", "baz", "foo"]
        exports = {e.exported_name: e for e in _of(ctx, TypeScriptExport)}
        for name in ("foo", "baz", "bar"):
            assert exports[name].target_id == functions[name].id

    def test_bracket_notation_commonjs_exports(self, tmp_path):
        content = "exports['foo'] = 1;\nmodule.exports[\"bar\"] = function () {};\n"
        module, ctx = _parse(tmp_path, "b.js", content)
        assert sorted(e.exported_name for e in _of(ctx, TypeScriptExport)) == [
            "bar",
            "foo",
        ]
        assert module.module_kind == "cjs"


class TestCodeRabbitFifthRound:
    def test_empty_bracket_export_name_is_not_a_star_export(self, tmp_path):
        _, ctx = _parse(tmp_path, "e.js", "exports[''] = 1;\nexport * from './x';\n")
        fqns = sorted(entity_fqn(e) for e in _of(ctx, TypeScriptExport))
        assert len(set(fqns)) == 2

    def test_require_in_a_computed_method_name_is_a_dependency(self, tmp_path):
        content = "class C { [require('dep').name](require) { require('inner'); } }\n"
        _, ctx = _parse(tmp_path, "c.js", content)
        assert [i.specifier for i in _of(ctx, TypeScriptImport)] == ["dep"]

    def test_bracket_notation_module_exports_object(self, tmp_path):
        content = "module['exports']['foo'] = 1;\nmodule['exports'] = bar;\n"
        _, ctx = _parse(tmp_path, "m.js", content)
        assert sorted(e.exported_name for e in _of(ctx, TypeScriptExport)) == [
            "export=",
            "foo",
        ]

    def test_chain_continues_through_a_local_alias(self, tmp_path):
        _, ctx = _parse(tmp_path, "a.js", "exports.a = local = exports.b = 1;\n")
        exports = {e.exported_name: e for e in _of(ctx, TypeScriptExport)}
        assert sorted(exports) == ["a", "b"]
        assert exports["a"].value_range == exports["b"].value_range


class TestEighthReviewFindings:
    def test_void_placeholders_yield_to_real_assignments(self, tmp_path):
        content = (
            "exports.z = exports.y = exports.x = void 0;\n"
            "exports.foo = void 0;\n"
            "function foo() {}\n"
            "exports.foo = foo;\n"
            "exports.z = 1;\n"
        )
        _, ctx = _parse(tmp_path, "t.js", content)
        exports = [e.exported_name for e in _of(ctx, TypeScriptExport)]
        assert sorted(exports) == ["foo", "x", "y", "z"]
        by_name = {e.exported_name: e for e in _of(ctx, TypeScriptExport)}
        assert by_name["foo"].local_name == "foo"
        assert by_name["z"].value_range.lineno == 5

    def test_global_block_inside_an_ambient_module(self, tmp_path):
        content = (
            'declare module "acme-buffer" {\n'
            "  global { interface AcmeBufferConstructor { x: number } }\n"
            "  export const y: number;\n"
            "}\n"
        )
        module, ctx = _parse(tmp_path, "a.d.ts", content)
        assert "acme-buffer.global.AcmeBufferConstructor" in _by_fqn(
            ctx, TypeScriptInterface
        )
        assert "acme-buffer.y" in _by_fqn(ctx, TypeScriptVariable)
        assert not module.has_syntax_errors

    def test_anonymous_default_function_signature(self, tmp_path):
        content = "export default function (a?: string): number;\n"
        module, ctx = _parse(tmp_path, "b.d.ts", content)
        (function,) = _of(ctx, TypeScriptFunction)
        (export,) = _of(ctx, TypeScriptExport)
        assert (function.name, function.has_body) == ("default", False)
        assert (export.exported_name, export.target_id) == ("default", function.id)
        assert function.signature is not None
        assert not module.has_syntax_errors


class TestWholeFileCommonJs:
    def _exports(self, tmp_path, name, content):
        module, ctx = _parse(tmp_path, name, content)
        return module, ctx, sorted(e.exported_name for e in _of(ctx, TypeScriptExport))

    def test_assignment_inside_an_initializer(self, tmp_path):
        module, ctx, names = self._exports(
            tmp_path, "a.js", "var foo = module.exports = function () {};\n"
        )
        assert names == ["export="]
        assert module.module_kind == "cjs"
        (function,) = _of(ctx, TypeScriptFunction)
        (export,) = _of(ctx, TypeScriptExport)
        assert export.target_id == function.id

    def test_alias_chain_inside_an_initializer(self, tmp_path):
        module, _, names = self._exports(
            tmp_path, "b.js", "var app = exports = module.exports = {};\n"
        )
        assert (names, module.module_kind) == (["export="], "cjs")

    def test_comma_sequences(self, tmp_path):
        _, _, names = self._exports(
            tmp_path,
            "c.js",
            "exports.a = 1, exports.b = 2;\n"
            "module.exports = _x, module.exports.__esModule = true;\n",
        )
        assert names == ["__esModule", "a", "b", "export="]

    def test_blocks_try_iife_and_umd(self, tmp_path):
        content = (
            "if (process.env.X) { module.exports.a = 1; } else { exports.b = 2; }\n"
            "try { exports.c = require('./c'); } catch (e) { exports.d = null; }\n"
            "(function () { exports.e = 3; })();\n"
            "(function (root, factory) {\n"
            "  if (typeof exports === 'object') factory(exports);\n"
            "})(this, function (exports) {\n"
            "  exports.total = function (invoice) { return invoice.amount; };\n"
            "});\n"
        )
        module, ctx, names = self._exports(tmp_path, "u.js", content)
        assert names == ["a", "b", "c", "d", "e", "total"]
        assert module.module_kind == "cjs"
        assert [i.specifier for i in _of(ctx, TypeScriptImport)] == ["./c"]
        assert "u.total" in _by_fqn(ctx, TypeScriptFunction)

    def test_define_property_exports(self, tmp_path):
        content = (
            'Object.defineProperty(exports, "__esModule", { value: true });\n'
            'Object.defineProperty(exports, "d", { enumerable: true, get: function () { return m.d; } });\n'
            'Object.defineProperty(module.exports, "e", { value: 1 });\n'
            'Object.defineProperty(other, "f", { value: 1 });\n'
        )
        module, _, names = self._exports(tmp_path, "d.js", content)
        assert names == ["__esModule", "d", "e"]
        assert module.module_kind == "cjs"

    def test_top_level_assignments_are_recorded_once(self, tmp_path):
        _, _, names = self._exports(
            tmp_path, "o.js", "exports.a = exports.b = 1;\nmodule.exports.c = 2;\n"
        )
        assert names == ["a", "b", "c"]


class TestImportAttributeReExports:
    def test_re_exports_with_attributes_are_recorded(self, tmp_path):
        content = (
            'export { default as rates } from "./rates.json" with { type: "json" };\n'
            'export * from "./more.json" with { type: "json" };\n'
            "export const y = 1;\n"
        )
        module, ctx = _parse(tmp_path, "r.ts", content)
        exports = {
            (e.export_kind, e.exported_name, e.specifier)
            for e in _of(ctx, TypeScriptExport)
        }
        assert ("re_export", "rates", "./rates.json") in exports
        assert ("star", None, "./more.json") in exports
        assert ("named", "y", None) in exports
        assert not module.has_syntax_errors
        y = _by_fqn(ctx, TypeScriptVariable)["r.y"]
        assert y.source_range.lineno == 3

    def test_javascript_re_export_with_attributes(self, tmp_path):
        content = 'export { a } from "./a.json" with { type: "json" };\n'
        module, ctx = _parse(tmp_path, "r.js", content)
        assert [e.exported_name for e in _of(ctx, TypeScriptExport)] == ["a"]
        assert not module.has_syntax_errors


class TestCodeRabbitSixthRound:
    def test_comment_between_global_and_its_block(self, tmp_path):
        content = 'declare module "m" { global /* note */ { interface X {} } }\n'
        module, ctx = _parse(tmp_path, "g.d.ts", content)
        assert "m.global.X" in _by_fqn(ctx, TypeScriptInterface)
        assert not module.has_syntax_errors

    def test_broken_default_signature_stays_flagged(self, tmp_path):
        module, _ = _parse(
            tmp_path, "s.d.ts", "export default function (x: string): string extra;\n"
        )
        assert module.has_syntax_errors

    def test_recovered_global_namespace_spans_its_block(self, tmp_path):
        content = 'declare module "m" {\n  global {\n    interface X {}\n  }\n}\n'
        _, ctx = _parse(tmp_path, "h.d.ts", content)
        space = _by_fqn(ctx, TypeScriptNamespace)["m.global"]
        assert (space.source_range.lineno, space.source_range.end_lineno) == (2, 4)

    @pytest.mark.parametrize(
        "annotation", ["x is string", "asserts x", "asserts x is string"]
    )
    def test_default_signature_keeps_predicate_return_types(self, tmp_path, annotation):
        content = f"export default function (x: unknown): {annotation};\n"
        module, ctx = _parse(tmp_path, "p.d.ts", content)
        (function,) = _of(ctx, TypeScriptFunction)
        assert function.signature.return_type_range is not None
        assert not module.has_syntax_errors

    def test_module_subscript_needs_a_string_index(self, tmp_path):
        module, ctx = _parse(
            tmp_path, "i.js", 'const exports = "other";\nmodule[exports].foo = 1;\n'
        )
        assert _of(ctx, TypeScriptExport) == []
        assert module.module_kind == "script"
