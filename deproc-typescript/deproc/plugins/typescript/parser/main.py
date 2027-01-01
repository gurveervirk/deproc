import os
import posixpath
from dataclasses import dataclass, field

from deproc.core.context import Context
from deproc.core.interfaces import SourceParser
from deproc.core.interfaces.parser.models import Signature, SymbolID
from tree_sitter import Node

from .models import (
    Annotation,
    SimpleBinding,
    SourceRange,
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
from .utils.tree_sitter_typescript import (
    blank_export_attributes,
    create_source_range,
    get_parser,
    has_token,
    name_value,
    node_text,
    query_matches,
    require_calls,
    string_value,
)

TYPESCRIPT_EXTENSIONS = [".ts", ".tsx", ".mts", ".cts"]
JAVASCRIPT_EXTENSIONS = [".js", ".jsx", ".mjs", ".cjs"]

_DIALECT_BY_SUFFIX = (
    (".tsx", "tsx"),
    (".jsx", "jsx"),
    (".mts", "ts"),
    (".cts", "ts"),
    (".ts", "ts"),
    (".mjs", "js"),
    (".cjs", "js"),
    (".js", "js"),
)
_DECLARATION_SUFFIXES = (".d.ts", ".d.mts", ".d.cts")
_STRIPPED_SUFFIXES = (
    *_DECLARATION_SUFFIXES,
    *(suffix for suffix, _ in _DIALECT_BY_SUFFIX),
)
_DIRECTORY_INDEX_SUFFIXES = (".d.ts", ".ts", ".tsx", ".js", ".jsx")
_ESM_SUFFIXES = (".mjs", ".mts")
_CJS_SUFFIXES = (".cjs", ".cts")

_CLASS_NODES = {"class_declaration", "abstract_class_declaration", "class"}
_FUNCTION_NODES = {
    "function_declaration",
    "generator_function_declaration",
    "function_signature",
    "function_expression",
    "function",
    "generator_function",
    "arrow_function",
}
_REQUIRE_SCOPE_NODES = {*_FUNCTION_NODES, "method_definition"}
_FIELD_NODES = {"public_field_definition", "field_definition"}
_METHOD_SIGNATURE_NODES = {"abstract_method_signature", "method_signature"}


def dialect_for_path(path: str) -> str | None:
    lowered = path.lower()
    for suffix, dialect in _DIALECT_BY_SUFFIX:
        if lowered.endswith(suffix):
            return dialect
    return None


def module_fqn_for_path(relative_path: str) -> str:
    fqn = relative_path.replace("\\", "/")
    stripped = None
    for suffix in _STRIPPED_SUFFIXES:
        if fqn.lower().endswith(suffix):
            fqn = fqn[: -len(suffix)]
            stripped = suffix
            break
    if stripped in _DIRECTORY_INDEX_SUFFIXES and fqn.endswith("/index"):
        return fqn[: -len("/index")]
    return fqn


def _is_type_keyword_error(node: Node) -> bool:
    return (
        node.type == "ERROR"
        and node.parent is not None
        and node.parent.type == "export_statement"
        and node_text(node) == "type"
        and node.next_sibling is not None
        and node.next_sibling.type in ("*", "namespace_export")
    )


def _identifier_parts(node: Node | None) -> list[str]:
    if node is None:
        return [""]
    if node.type in ("nested_identifier", "member_expression"):
        return [
            *_identifier_parts(node.child_by_field_name("object")),
            node_text(node.child_by_field_name("property")),
        ]
    return [node_text(node)]


def _export_require_specifier(statement: Node) -> str | None:
    declaration = statement.child_by_field_name("declaration")
    if declaration is None or declaration.type != "import_alias":
        return None
    operands = [c for c in declaration.named_children if c.type != "comment"]
    if (
        len(operands) != 2
        or operands[1].type != "identifier"
        or node_text(operands[1]) != "require"
        or not any(c.is_missing for c in declaration.children)
    ):
        return None
    following = statement.next_named_sibling
    if following is None or following.type != "expression_statement":
        return None
    inner = next((c for c in following.named_children if c.type != "comment"), None)
    if inner is None or inner.type != "parenthesized_expression":
        return None
    args = [c for c in inner.named_children if c.type != "comment"]
    if len(args) == 1 and args[0].type == "string":
        return string_value(args[0])
    return None


def _is_export_require_gap(node: Node) -> bool:
    alias = node.parent
    return (
        alias is not None
        and alias.type == "import_alias"
        and alias.parent is not None
        and alias.parent.type == "export_statement"
        and _export_require_specifier(alias.parent) is not None
    )


def _next_code_sibling(node: Node) -> Node | None:
    following = node.next_named_sibling
    while following is not None and following.type == "comment":
        following = following.next_named_sibling
    return following


def _error_count(root: Node) -> int:
    count = 0
    stack = [root]
    while stack:
        node = stack.pop()
        if node.is_missing or node.type == "ERROR":
            count += 1
        stack.extend(c for c in node.children if c.has_error or c.is_missing)
    return count


_SIGNATURE_RETURN_NODES = {
    "type_annotation",
    "type_predicate_annotation",
    "asserts_annotation",
}
_SIGNATURE_PARTS = {"formal_parameters", "type_parameters", "comment"}


def _is_global_block_error(node: Node) -> bool:
    named = [c for c in node.named_children if c.type != "comment"]
    following = _next_code_sibling(node)
    return (
        node.type == "ERROR"
        and len(named) == 1
        and named[0].type == "identifier"
        and node_text(named[0]) == "global"
        and following is not None
        and following.type == "statement_block"
    )


def _is_default_signature_error(node: Node) -> bool:
    statement = node.parent
    if node.type != "ERROR" or statement is None:
        return False
    first = next((c for c in statement.named_children if c.type != "comment"), None)
    tokens = [c.type for c in node.children if not c.is_named]
    statement_parts = [c for c in statement.named_children if c.type != "comment"]
    return (
        statement.type == "expression_statement"
        and first is not None
        and first.type == "identifier"
        and node_text(first) == "export"
        and len(statement_parts) == 2
        and tokens == ["default", "function"]
        and sum(c.type == "formal_parameters" for c in node.named_children) == 1
        and sum(c.type in _SIGNATURE_RETURN_NODES for c in node.named_children) <= 1
        and all(
            c.type in _SIGNATURE_PARTS or c.type in _SIGNATURE_RETURN_NODES
            for c in node.named_children
        )
    )


def _has_syntax_errors(root: Node, dialect: str) -> bool:
    typescript = dialect in ("ts", "tsx")
    stack = [root]
    while stack:
        node = stack.pop()
        if (node.is_missing and not (typescript and _is_export_require_gap(node))) or (
            node.type == "ERROR"
            and not (
                typescript
                and (
                    _is_type_keyword_error(node)
                    or _is_global_block_error(node)
                    or _is_default_signature_error(node)
                )
            )
        ):
            return True
        stack.extend(
            child for child in node.children if child.has_error or child.is_missing
        )
    return False


@dataclass
class _Scope:
    fqn: str
    entity_id: SymbolID
    types: list[SymbolID] = field(default_factory=list)
    functions: list[SymbolID] = field(default_factory=list)
    variables: list[SymbolID] = field(default_factory=list)
    imports: list[SymbolID] = field(default_factory=list)
    exports: list[SymbolID] = field(default_factory=list)


class TypeScriptSourceParser(SourceParser):
    def __init__(self):
        self._context: Context | None = None
        self._source_id: str | None = None
        self._is_esm = False
        self._is_cjs = False
        self._exports_whole_module = False
        self._module_path = ""
        self._recorded_requires: set[int] = set()
        self._cjs_exported: set[tuple[SymbolID, str | None]] = set()
        self._recorded_assignments: set[int] = set()
        self._cjs_placeholders: dict[
            tuple[SymbolID, str | None], tuple[_Scope, Node, str, Node]
        ] = {}

    def parse_file(self, path: str, context: Context) -> TypeScriptModule:
        if not os.path.exists(path):
            raise FileNotFoundError(f"File not found: {path}")
        dialect = dialect_for_path(path)
        if dialect is None:
            raise ValueError(
                f"Unsupported file extension for TypeScript parser: {path}"
            )

        with open(path, "rb") as f:
            source = f.read().decode("utf-8", errors="replace")
        data = source.encode("utf-8")
        parser = get_parser(dialect)
        root = parser.parse(data).root_node
        if root.has_error:
            cleaned = blank_export_attributes(data)
            if cleaned != data:
                retry = parser.parse(cleaned).root_node
                if _error_count(retry) < _error_count(root):
                    root = retry

        relative_path = os.path.relpath(path, context.base_path).replace("\\", "/")
        lowered = path.lower()
        module = TypeScriptModule(
            fqn=module_fqn_for_path(relative_path),
            path=relative_path,
            source_root_id=context.source_root_id,
            source=source,
            docstring_range=None,
            dialect=dialect,
            is_declaration_file=lowered.endswith(_DECLARATION_SUFFIXES),
            has_syntax_errors=root.has_error and _has_syntax_errors(root, dialect),
        )
        self._context = context
        self._source_id = module.id
        self._module_path = relative_path
        self._is_esm = False
        self._is_cjs = False
        self._exports_whole_module = False
        self._recorded_requires = set()
        self._cjs_exported = set()
        self._recorded_assignments = set()
        self._cjs_placeholders = {}

        scope = _Scope(fqn=module.fqn, entity_id=module.id)
        self._statements(root, scope, ambient=False)
        for assignment in query_matches(root, dialect, "assignment"):
            if assignment.id not in self._recorded_assignments:
                self._commonjs_assignment(assignment, scope, assignment)
        for call in query_matches(root, dialect, "define_property"):
            self._define_property(call, scope)
        for call in require_calls(root, dialect):
            if (
                call.start_byte not in self._recorded_requires
                and self._require_specifier(call) is not None
                and not self._require_shadowed(call)
            ):
                self._record_require(scope, call)
        for key, (owner, site, kind, value) in self._cjs_placeholders.items():
            if key not in self._cjs_exported:
                self._export(owner, site, kind, key[1], value_range=self._sr(value))
        module.type_ids = scope.types
        module.function_ids = scope.functions
        module.variable_ids = scope.variables
        module.import_stmt_ids = scope.imports
        module.export_ids = scope.exports
        if lowered.endswith(_ESM_SUFFIXES) or (
            not lowered.endswith(_CJS_SUFFIXES)
            and self._is_esm
            and not self._exports_whole_module
        ):
            module.module_kind = "esm"
        elif lowered.endswith(_CJS_SUFFIXES) or self._is_cjs:
            module.module_kind = "cjs"
        context.entity_registry.add(module)
        return module

    def _mark(self, scope: _Scope, esm: bool) -> None:
        if scope.entity_id != self._source_id:
            return
        if esm:
            self._is_esm = True
        else:
            self._is_cjs = True

    def _add(self, entity):
        assert self._context is not None
        self._context.entity_registry.add(entity)
        return entity

    def _sr(self, node: Node) -> SourceRange:
        return create_source_range(node, source_id=self._source_id)

    def _span(self, start: Node, end: Node) -> SourceRange:
        return SourceRange(
            lineno=start.start_point.row + 1,
            end_lineno=end.end_point.row + 1,
            col_offset=start.start_point.column,
            end_col_offset=end.end_point.column,
            source_id=self._source_id,
        )

    def _statements(self, container: Node, scope: _Scope, ambient: bool) -> None:
        skip: int | None = None
        for child in container.named_children:
            if skip is not None and child.id == skip:
                skip = None
                continue
            if _is_global_block_error(child):
                block = _next_code_sibling(child)
                assert block is not None
                self._namespace_chain(child, ["global"], block, scope, True, end=block)
                skip = block.id
                continue
            self._statement(child, scope, ambient)

    def _statement(self, node: Node, scope: _Scope, ambient: bool) -> None:
        kind = node.type
        if kind == "import_statement":
            self._import_statement(node, scope)
        elif kind == "export_statement":
            self._export_statement(node, scope, ambient)
        elif kind == "expression_statement":
            self._expression_statement(node, scope, ambient)
        elif kind == "ERROR":
            for child in node.named_children:
                anonymous = (
                    child.type in _CLASS_NODES or child.type in _FUNCTION_NODES
                ) and child.child_by_field_name("name") is None
                if not anonymous:
                    self._statement(child, scope, ambient)
        else:
            self._declaration(node, scope, ambient)

    def _declaration(
        self,
        node: Node,
        scope: _Scope,
        ambient: bool,
        decorators: list[Annotation] | None = None,
        default_name: str | None = None,
    ) -> list[tuple[str, SymbolID]]:
        kind = node.type
        if kind == "ambient_declaration":
            results: list[tuple[str, SymbolID]] = []
            if has_token(node, "global"):
                body = next(
                    (c for c in node.named_children if c.type == "statement_block"),
                    None,
                )
                if body is not None:
                    results.append(
                        self._namespace_chain(node, ["global"], body, scope, True)
                    )
                return results
            for child in node.named_children:
                results.extend(
                    self._declaration(child, scope, True, decorators, default_name)
                )
            return results
        if kind in _CLASS_NODES:
            return [self._class(node, scope, ambient, decorators or [], default_name)]
        if kind == "interface_declaration":
            return [self._interface(node, scope, ambient)]
        if kind == "enum_declaration":
            return [self._enum(node, scope, ambient)]
        if kind == "type_alias_declaration":
            return [self._type_alias(node, scope, ambient)]
        if kind in ("internal_module", "module"):
            return [self._namespace(node, scope, ambient)]
        if kind in _FUNCTION_NODES:
            return [self._function(node, scope, ambient, default_name)]
        if kind in ("lexical_declaration", "variable_declaration"):
            return self._variables(node, scope, ambient)
        if kind == "import_alias":
            return [self._import_alias(node, scope)]
        return []

    def _import_alias(self, node: Node, scope: _Scope) -> tuple[str, SymbolID]:
        operands = [c for c in node.named_children if c.type != "comment"]
        local, target = [*operands, None, None][:2]
        name = node_text(local)
        entity = TypeScriptImport(
            parent_id=scope.entity_id,
            source_range=self._sr(node),
            fqn=f"{scope.fqn}.{name}",
            specifier=node_text(target),
            import_kind="import_alias",
            local_name=name,
        )
        scope.imports.append(self._add(entity).id)
        return name, entity.id

    def _docstring(self, node: Node) -> SourceRange | None:
        anchor = node
        while anchor.parent is not None and anchor.parent.type in (
            "export_statement",
            "ambient_declaration",
            "expression_statement",
            "assignment_expression",
        ):
            anchor = anchor.parent
        first = anchor
        previous = anchor.prev_named_sibling
        while previous is not None and previous.type == "decorator":
            first = previous
            previous = previous.prev_named_sibling
        if (
            previous is not None
            and previous.type == "comment"
            and node_text(previous).startswith("/**")
            and previous.end_point.row >= first.start_point.row - 1
        ):
            return self._sr(previous)
        return None

    def _annotation(self, decorator: Node) -> Annotation:
        expression = decorator.named_children[0] if decorator.named_children else None
        if expression is not None and expression.type == "call_expression":
            expression = expression.child_by_field_name("function")
        return Annotation(source_range=self._sr(decorator), name=node_text(expression))

    def _decorators(self, node: Node) -> list[Annotation]:
        return [self._annotation(c) for c in node.children if c.type == "decorator"]

    def _type_parameters(self, node: Node) -> list[str]:
        params = node.child_by_field_name("type_parameters")
        if params is None:
            return []
        return [
            node_text(p.child_by_field_name("name"))
            for p in params.named_children
            if p.type == "type_parameter"
        ]

    @staticmethod
    def _type_name(node: Node) -> str:
        if node.type == "generic_type":
            return node_text(node.child_by_field_name("name"))
        return node_text(node)

    def _export(
        self,
        scope: _Scope,
        node: Node,
        export_kind: str,
        exported_name: str | None = None,
        local_name: str | None = None,
        specifier: str | None = None,
        target_id: SymbolID | None = None,
        value_range: SourceRange | None = None,
        is_type_only: bool = False,
        source_range: SourceRange | None = None,
    ) -> None:
        export = TypeScriptExport(
            parent_id=scope.entity_id,
            fqn=f"{scope.fqn}.{'*' if exported_name is None else exported_name}",
            source_range=source_range or self._sr(node),
            export_kind=export_kind,
            exported_name=exported_name,
            local_name=local_name,
            specifier=specifier,
            target_id=target_id,
            value_range=value_range,
            is_type_only=is_type_only,
        )
        scope.exports.append(self._add(export).id)
        if export_kind.startswith("cjs_"):
            self._cjs_exported.add((scope.entity_id, exported_name))

    def _import(
        self,
        scope: _Scope,
        node: Node,
        import_kind: str,
        specifier: str,
        imported_name: str | None = None,
        local_name: str | None = None,
        is_type_only: bool = False,
    ) -> None:
        entity = TypeScriptImport(
            parent_id=scope.entity_id,
            source_range=self._sr(node),
            fqn=f"{scope.fqn}.{local_name}" if local_name else None,
            specifier=specifier,
            import_kind=import_kind,
            imported_name=imported_name,
            local_name=local_name,
            is_type_only=is_type_only,
        )
        scope.imports.append(self._add(entity).id)

    def _import_statement(self, node: Node, scope: _Scope) -> None:
        is_type_only = has_token(node, "type")
        require_clause = next(
            (c for c in node.named_children if c.type == "import_require_clause"), None
        )
        if require_clause is not None:
            local = next(
                (c for c in require_clause.named_children if c.type == "identifier"),
                None,
            )
            specifier = string_value(require_clause.child_by_field_name("source"))
            self._import(
                scope,
                node,
                "import_equals",
                specifier,
                local_name=node_text(local),
                is_type_only=is_type_only,
            )
            self._mark(scope, esm=False)
            return
        self._mark(scope, esm=True)
        specifier = string_value(node.child_by_field_name("source"))
        clause = next(
            (c for c in node.named_children if c.type == "import_clause"), None
        )
        if clause is None:
            self._import(scope, node, "side_effect", specifier)
            return
        first_import = len(scope.imports)
        for part in clause.named_children:
            if part.type == "identifier":
                self._import(
                    scope,
                    part,
                    "default",
                    specifier,
                    "default",
                    node_text(part),
                    is_type_only,
                )
            elif part.type == "namespace_import":
                local = next(
                    (c for c in part.named_children if c.type == "identifier"), None
                )
                self._import(
                    scope,
                    part,
                    "namespace",
                    specifier,
                    None,
                    node_text(local),
                    is_type_only,
                )
            elif part.type == "named_imports":
                for spec in part.named_children:
                    if spec.type != "import_specifier":
                        continue
                    name = name_value(spec.child_by_field_name("name"))
                    alias = spec.child_by_field_name("alias")
                    self._import(
                        scope,
                        spec,
                        "named",
                        specifier,
                        name,
                        name_value(alias) if alias is not None else name,
                        is_type_only or has_token(spec, "type"),
                    )
        if len(scope.imports) == first_import:
            self._import(
                scope, node, "side_effect", specifier, is_type_only=is_type_only
            )

    def _export_statement(self, node: Node, scope: _Scope, ambient: bool) -> None:
        is_default = has_token(node, "default")
        is_type_only = has_token(node, "type") or any(
            _is_type_keyword_error(c) for c in node.children
        )
        declaration = node.child_by_field_name("declaration")
        value = node.child_by_field_name("value")
        source = node.child_by_field_name("source")
        export_require = _export_require_specifier(node)
        if export_require is not None and declaration is not None:
            self._export_import_require(node, declaration, export_require, scope)
            return
        if declaration is not None:
            self._mark(scope, esm=True)
            results = self._declaration(
                declaration,
                scope,
                ambient,
                self._decorators(node),
                "default" if is_default else None,
            )
            multiple = len(results) > 1
            for name, entity_id in results:
                target = (
                    self._context.entity_registry.get(entity_id)
                    if multiple and self._context
                    else None
                )
                self._export(
                    scope,
                    node,
                    "default" if is_default else "named",
                    "default" if is_default else name,
                    name,
                    target_id=entity_id,
                    source_range=getattr(target, "source_range", None),
                )
            return
        if value is not None:
            self._mark(scope, esm=True)
            if value.type in _CLASS_NODES or value.type in _FUNCTION_NODES:
                ((name, entity_id),) = self._declaration(
                    value, scope, ambient, self._decorators(node), "default"
                )
                self._export(
                    scope, node, "default", "default", name, target_id=entity_id
                )
            elif value.type == "identifier":
                self._export(scope, node, "default", "default", node_text(value))
            else:
                self._export(
                    scope, node, "default", "default", value_range=self._sr(value)
                )
            return
        clause = next(
            (c for c in node.named_children if c.type == "export_clause"), None
        )
        if source is not None:
            self._mark(scope, esm=True)
            specifier = string_value(source)
            namespace = next(
                (c for c in node.named_children if c.type == "namespace_export"), None
            )
            if clause is not None:
                for spec in clause.named_children:
                    if spec.type != "export_specifier":
                        continue
                    name = name_value(spec.child_by_field_name("name"))
                    alias = spec.child_by_field_name("alias")
                    self._export(
                        scope,
                        spec,
                        "re_export",
                        name_value(alias) if alias is not None else name,
                        name,
                        specifier,
                        is_type_only=is_type_only or has_token(spec, "type"),
                    )
            elif namespace is not None:
                local = next((c for c in namespace.named_children), None)
                self._export(
                    scope,
                    node,
                    "star_as",
                    name_value(local),
                    specifier=specifier,
                    is_type_only=is_type_only,
                )
            else:
                self._export(
                    scope, node, "star", specifier=specifier, is_type_only=is_type_only
                )
            return
        if clause is not None:
            self._mark(scope, esm=True)
            for spec in clause.named_children:
                if spec.type != "export_specifier":
                    continue
                name = name_value(spec.child_by_field_name("name"))
                alias = spec.child_by_field_name("alias")
                self._export(
                    scope,
                    spec,
                    "named",
                    name_value(alias) if alias is not None else name,
                    name,
                    is_type_only=is_type_only or has_token(spec, "type"),
                )
            return
        target = next((c for c in node.named_children if c.type != "comment"), None)
        if has_token(node, "="):
            self._mark(scope, esm=False)
            if scope.entity_id == self._source_id:
                self._exports_whole_module = True
            local = (
                node_text(target)
                if target is not None and target.type == "identifier"
                else None
            )
            self._export(
                scope,
                node,
                "export_equals",
                "export=",
                local_name=local,
                value_range=self._sr(target)
                if target is not None and local is None
                else None,
            )
        elif has_token(node, "namespace"):
            self._export(scope, node, "namespace_as", node_text(target))

    def _export_import_require(
        self, node: Node, declaration: Node, specifier: str, scope: _Scope
    ) -> None:
        local = next(c for c in declaration.named_children if c.type != "comment")
        name = node_text(local)
        following = node.next_named_sibling or node
        entity = TypeScriptImport(
            parent_id=scope.entity_id,
            source_range=self._span(node, following),
            fqn=f"{scope.fqn}.{name}",
            specifier=specifier,
            import_kind="import_equals",
            local_name=name,
        )
        scope.imports.append(self._add(entity).id)
        self._mark(scope, esm=False)
        self._export(
            scope,
            node,
            "named",
            name,
            name,
            target_id=entity.id,
            source_range=entity.source_range,
        )

    def _default_signature(
        self, node: Node, error: Node, scope: _Scope, ambient: bool
    ) -> None:
        parameters = next(
            c for c in error.named_children if c.type == "formal_parameters"
        )
        return_type = next(
            (c for c in error.named_children if c.type in _SIGNATURE_RETURN_NODES), None
        )
        type_parameters = next(
            (c for c in error.named_children if c.type == "type_parameters"), None
        )
        function = TypeScriptFunction(
            name="default",
            fqn=f"{scope.fqn}.default",
            parent_id=scope.entity_id,
            type="FUNCTION",
            source_range=self._sr(node),
            docstring_range=self._docstring(node),
            signature=Signature(
                signature_range=self._span(error, return_type or parameters),
                arguments_range=self._sr(parameters),
                return_type_range=self._sr(return_type)
                if return_type is not None
                else None,
            ),
            is_async=False,
            is_generator=False,
            is_ambient=ambient,
            has_body=False,
            type_parameters=[
                node_text(p.child_by_field_name("name"))
                for p in type_parameters.named_children
                if p.type == "type_parameter"
            ]
            if type_parameters is not None
            else [],
        )
        scope.functions.append(self._add(function).id)
        self._mark(scope, esm=True)
        self._export(
            scope, node, "default", "default", "default", target_id=function.id
        )

    def _record_require(self, scope: _Scope, call: Node) -> None:
        self._recorded_requires.add(call.start_byte)
        self._mark(scope, esm=False)
        self._import(scope, call, "require", self._require_specifier(call) or "")

    def _require_shadowed(self, call: Node) -> bool:
        child, node = call, call.parent
        while node is not None:
            if node.type in _REQUIRE_SCOPE_NODES and self._binds_require(node):
                name = node.child_by_field_name("name")
                if name is None or name.id != child.id:
                    return True
            child, node = node, node.parent
        return False

    @staticmethod
    def _require_specifier(node: Node | None) -> str | None:
        if node is None or node.type != "call_expression":
            return None
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        if function is None or node_text(function) != "require" or arguments is None:
            return None
        args = [a for a in arguments.named_children if a.type != "comment"]
        if len(args) == 1 and args[0].type == "string":
            return string_value(args[0])
        return None

    @staticmethod
    def _commonjs_target(left: Node) -> tuple[str, str | None] | None:
        if left.type == "subscript_expression":
            index = left.child_by_field_name("index")
            if index is None or index.type != "string":
                return None
            prop = string_value(index)
        elif left.type == "member_expression":
            prop = node_text(left.child_by_field_name("property"))
        else:
            return None
        obj = left.child_by_field_name("object")
        if obj is None:
            return None
        if (
            obj.type == "identifier"
            and node_text(obj) == "module"
            and prop == "exports"
        ):
            return ("default", None)
        if obj.type == "identifier" and node_text(obj) == "exports":
            return ("named", prop)
        if obj.type in ("member_expression", "subscript_expression"):
            inner = obj.child_by_field_name("object")
            key = (
                obj.child_by_field_name("property")
                if obj.type == "member_expression"
                else obj.child_by_field_name("index")
            )
            if obj.type == "subscript_expression":
                key_text = (
                    string_value(key)
                    if key is not None and key.type == "string"
                    else None
                )
            else:
                key_text = node_text(key)
            if (
                inner is not None
                and inner.type == "identifier"
                and node_text(inner) == "module"
                and key_text == "exports"
            ):
                return ("named", prop)
        return None

    def _expression_statement(self, node: Node, scope: _Scope, ambient: bool) -> None:
        expression = next((c for c in node.named_children if c.type != "comment"), None)
        if expression is None:
            return
        error = next((c for c in node.named_children if c.type == "ERROR"), None)
        if error is not None and _is_default_signature_error(error):
            self._default_signature(node, error, scope, ambient)
            return
        if expression.type in ("internal_module", "module"):
            self._declaration(expression, scope, ambient)
            return
        specifier = self._require_specifier(expression)
        if specifier is not None:
            self._recorded_requires.add(expression.start_byte)
            self._mark(scope, esm=False)
            self._import(scope, node, "side_effect", specifier)
            return
        if expression.type == "assignment_expression":
            self._commonjs_assignment(expression, scope, node)

    def _define_property(self, call: Node, scope: _Scope) -> None:
        arguments = call.child_by_field_name("arguments")
        args = [
            a
            for a in (arguments.named_children if arguments is not None else [])
            if a.type != "comment"
        ]
        if len(args) != 3 or args[1].type != "string":
            return
        target = args[0]
        is_exports = (
            target.type == "identifier" and node_text(target) == "exports"
        ) or (self._commonjs_target(target) == ("default", None))
        if not is_exports:
            return
        self._mark(scope, esm=False)
        self._export(
            scope,
            call,
            "cjs_named",
            string_value(args[1]),
            value_range=self._sr(args[2]),
        )

    def _commonjs_assignment(self, expression: Node, scope: _Scope, site: Node) -> bool:
        chain = [expression]
        while True:
            outer_left = expression.child_by_field_name("left")
            outer_right = expression.child_by_field_name("right")
            if (
                outer_left is None
                or outer_left.type != "identifier"
                or node_text(outer_left) != "exports"
                or outer_right is None
                or outer_right.type != "assignment_expression"
            ):
                break
            expression = outer_right
            chain.append(expression)
        left = expression.child_by_field_name("left")
        right = expression.child_by_field_name("right")
        target = self._commonjs_target(left) if left is not None else None
        if target is None or right is None:
            return False
        targets: list[tuple[str, str | None, Node]] = [(*target, site)]
        while right.type == "assignment_expression":
            chain.append(right)
            inner_left = right.child_by_field_name("left")
            inner_right = right.child_by_field_name("right")
            if inner_left is None or inner_right is None:
                break
            inner = self._commonjs_target(inner_left)
            if inner is not None:
                targets.append((*inner, right))
            elif inner_left.type != "identifier":
                break
            right = inner_right
        self._recorded_assignments.update(n.id for n in chain)
        self._mark(scope, esm=False)
        if (
            right.type == "unary_expression"
            and has_token(right, "void")
            and node_text(right.child_by_field_name("argument")) == "0"
        ):
            for kind, name, site in targets:
                export_kind = "cjs_default" if kind == "default" else "cjs_named"
                exported_name = "export=" if kind == "default" else name
                self._cjs_placeholders.setdefault(
                    (scope.entity_id, exported_name),
                    (scope, site, export_kind, right),
                )
            return True
        for call in self._require_calls(right):
            self._record_require(scope, call)
        direct = self._require_specifier(right)
        declared = None
        if direct is None and (
            right.type in _FUNCTION_NODES or right.type in _CLASS_NODES
        ):
            inner_kind, inner_name, _ = targets[-1]
            (declared,) = self._declaration(
                right,
                scope,
                False,
                default_name="default" if inner_kind == "default" else inner_name,
            )
        for kind, name, site in targets:
            export_kind = "cjs_default" if kind == "default" else "cjs_named"
            exported_name = "export=" if kind == "default" else name
            if direct is not None:
                self._export(scope, site, export_kind, exported_name, specifier=direct)
            elif declared is not None:
                local, entity_id = declared
                self._export(
                    scope,
                    site,
                    export_kind,
                    exported_name,
                    local if kind == "default" else None,
                    target_id=entity_id,
                )
            elif right.type == "identifier":
                self._export(scope, site, export_kind, exported_name, node_text(right))
            else:
                self._export(
                    scope, site, export_kind, exported_name, value_range=self._sr(right)
                )
        if (
            direct is None
            and right.type == "object"
            and any(kind == "default" for kind, _, _ in targets)
        ):
            for prop in right.named_children:
                if prop.type == "method_definition":
                    name, entity_id = self._function(prop, scope, False)
                    self._export(scope, prop, "cjs_named", name, target_id=entity_id)
                elif prop.type == "shorthand_property_identifier":
                    self._export(
                        scope, prop, "cjs_named", node_text(prop), node_text(prop)
                    )
                elif prop.type == "pair":
                    key = name_value(prop.child_by_field_name("key"))
                    pair_value = prop.child_by_field_name("value")
                    if pair_value is not None and (
                        pair_value.type in _FUNCTION_NODES
                        or pair_value.type in _CLASS_NODES
                    ):
                        ((_, entity_id),) = self._declaration(
                            pair_value, scope, False, default_name=key
                        )
                        self._export(scope, prop, "cjs_named", key, target_id=entity_id)
                        continue
                    local_name = (
                        node_text(pair_value)
                        if pair_value is not None and pair_value.type == "identifier"
                        else None
                    )
                    self._export(scope, prop, "cjs_named", key, local_name)
        return True

    def _binds_require(self, function: Node) -> bool:
        parameters = function.child_by_field_name(
            "parameters"
        ) or function.child_by_field_name("parameter")
        if parameters is None:
            return False
        patterns = [parameters] if parameters.type == "identifier" else []
        for param in parameters.named_children:
            pattern = param.child_by_field_name("pattern") or param
            if pattern.type in ("assignment_pattern", "object_assignment_pattern"):
                pattern = pattern.child_by_field_name("left") or pattern
            patterns.append(pattern)
        return any(
            node_text(ident) == "require"
            for pattern in patterns
            for ident in self._binding_identifiers(pattern)
        )

    def _require_calls(self, node: Node) -> list[Node]:
        calls = []
        stack = [node]
        while stack:
            current = stack.pop()
            if self._require_specifier(current) is not None:
                calls.append(current)
            if current.type in _REQUIRE_SCOPE_NODES and self._binds_require(current):
                name = current.child_by_field_name("name")
                if name is not None:
                    stack.append(name)
                continue
            stack.extend(reversed(current.named_children))
        return calls

    def _binding_identifiers(self, node: Node | None) -> list[Node]:
        if node is None:
            return []
        if node.type in ("identifier", "shorthand_property_identifier_pattern"):
            return [node]
        if node.type == "pair_pattern":
            return self._binding_identifiers(node.child_by_field_name("value"))
        if node.type in ("assignment_pattern", "object_assignment_pattern"):
            return self._binding_identifiers(node.child_by_field_name("left"))
        result: list[Node] = []
        for child in node.named_children:
            result.extend(self._binding_identifiers(child))
        return result

    def _require_pattern(
        self, pattern: Node, specifier: str, scope: _Scope
    ) -> list[Node]:
        leftovers = []
        for prop in pattern.named_children:
            if prop.type == "shorthand_property_identifier_pattern":
                self._import(
                    scope, prop, "require", specifier, node_text(prop), node_text(prop)
                )
            elif prop.type == "object_assignment_pattern":
                left = prop.child_by_field_name("left")
                self._import(
                    scope, prop, "require", specifier, node_text(left), node_text(left)
                )
            elif prop.type == "pair_pattern":
                key = name_value(prop.child_by_field_name("key"))
                value = prop.child_by_field_name("value")
                if value is not None and value.type == "assignment_pattern":
                    value = value.child_by_field_name("left")
                if value is not None and value.type == "identifier":
                    self._import(
                        scope, prop, "require", specifier, key, node_text(value)
                    )
                elif value is not None:
                    leftovers.append(value)
            elif prop.type == "rest_pattern":
                ident = next(
                    (c for c in prop.named_children if c.type == "identifier"), None
                )
                if ident is not None:
                    self._import(
                        scope, prop, "require", specifier, None, node_text(ident)
                    )
            elif prop.type != "comment":
                leftovers.append(prop)
        return leftovers

    def _variables(
        self, node: Node, scope: _Scope, ambient: bool
    ) -> list[tuple[str, SymbolID]]:
        kind_node = node.child_by_field_name("kind")
        kind = node_text(kind_node) if kind_node is not None else "var"
        results = []
        for declarator in node.named_children:
            if declarator.type != "variable_declarator":
                continue
            name_node = declarator.child_by_field_name("name")
            value = declarator.child_by_field_name("value")
            type_node = declarator.child_by_field_name("type")
            specifier = self._require_specifier(value)
            if specifier is None and value is not None:
                for call in self._require_calls(value):
                    self._record_require(scope, call)
            if specifier is not None and name_node is not None and value is not None:
                self._recorded_requires.add(value.start_byte)
                self._mark(scope, esm=False)
                first_import = len(scope.imports)
                if name_node.type == "identifier":
                    self._import(
                        scope,
                        declarator,
                        "require",
                        specifier,
                        None,
                        node_text(name_node),
                    )
                    leftovers = []
                else:
                    leftovers = (
                        self._require_pattern(name_node, specifier, scope)
                        if name_node.type == "object_pattern"
                        else [name_node]
                    )
                if len(scope.imports) == first_import:
                    self._import(scope, declarator, "require", specifier)
                for import_id in scope.imports[first_import:]:
                    imported = (
                        self._context.entity_registry.get(import_id)
                        if self._context
                        else None
                    )
                    if isinstance(imported, TypeScriptImport) and imported.local_name:
                        results.append((imported.local_name, import_id))
                identifiers = [
                    ident
                    for part in leftovers
                    for ident in self._binding_identifiers(part)
                ]
                single = False
            else:
                identifiers = self._binding_identifiers(name_node)
                single = name_node is not None and name_node.type == "identifier"
            for ident in identifiers:
                name = node_text(ident)
                variable = TypeScriptVariable(
                    parent_id=scope.entity_id,
                    source_range=self._sr(declarator if single else ident),
                    variable_binding=SimpleBinding(
                        name=name, fqn=f"{scope.fqn}.{name}"
                    ),
                    value_range=self._sr(value)
                    if single and value is not None
                    else None,
                    type_annotation=self._sr(type_node)
                    if type_node is not None
                    else None,
                    modifiers=[kind],
                    is_ambient=ambient,
                )
                scope.variables.append(self._add(variable).id)
                results.append((name, variable.id))
        return results

    def _function(
        self,
        node: Node,
        scope: _Scope,
        ambient: bool,
        default_name: str | None = None,
        entity_type: str = "FUNCTION",
    ) -> tuple[str, SymbolID]:
        name_node = node.child_by_field_name("name")
        name = (
            name_value(name_node)
            if name_node is not None
            else (default_name or "default")
        )
        if entity_type in ("METHOD", "CONSTRUCTOR", "GETTER", "SETTER"):
            entity_type = self._member_kind(node, name, entity_type)
        function = TypeScriptFunction(
            name=name,
            fqn=f"{scope.fqn}.{name}",
            parent_id=scope.entity_id,
            type=entity_type,
            source_range=self._sr(node),
            docstring_range=self._docstring(node),
            signature=self._signature(node),
            is_async=has_token(node, "async"),
            is_generator=has_token(node, "*") or "generator" in node.type,
            is_ambient=ambient,
            has_body=node.child_by_field_name("body") is not None,
            type_parameters=self._type_parameters(node),
        )
        scope.functions.append(self._add(function).id)
        return name, function.id

    @staticmethod
    def _member_kind(node: Node, name: str, default: str) -> str:
        if name == "constructor":
            return "CONSTRUCTOR"
        if has_token(node, "get"):
            return "GETTER"
        if has_token(node, "set"):
            return "SETTER"
        return default

    def _signature(self, node: Node) -> Signature | None:
        parameters = node.child_by_field_name("parameters") or node.child_by_field_name(
            "parameter"
        )
        if parameters is None:
            return None
        return_type = node.child_by_field_name("return_type")
        return Signature(
            signature_range=self._span(node, return_type or parameters),
            arguments_range=self._sr(parameters),
            return_type_range=self._sr(return_type)
            if return_type is not None
            else None,
        )

    def _class(
        self,
        node: Node,
        scope: _Scope,
        ambient: bool,
        decorators: list[Annotation],
        default_name: str | None,
    ) -> tuple[str, SymbolID]:
        name_node = node.child_by_field_name("name")
        name = (
            node_text(name_node)
            if name_node is not None
            else (default_name or "default")
        )
        fqn = f"{scope.fqn}.{name}"
        extends = None
        implements: list[str] = []
        heritage = next(
            (c for c in node.named_children if c.type == "class_heritage"), None
        )
        if heritage is not None:
            for clause in heritage.named_children:
                if clause.type == "extends_clause":
                    value = clause.child_by_field_name("value")
                    extends = node_text(value) if value is not None else None
                elif clause.type == "implements_clause":
                    implements = [self._type_name(t) for t in clause.named_children]
                elif extends is None:
                    extends = node_text(clause)
        cls = TypeScriptClass(
            name=name,
            fqn=fqn,
            parent_id=scope.entity_id,
            source_range=self._sr(node),
            docstring_range=self._docstring(node),
            annotations=[*decorators, *self._decorators(node)],
            visibility=None,
            is_abstract=node.type == "abstract_class_declaration"
            or has_token(node, "abstract"),
            is_ambient=ambient,
            extends=extends,
            implements=implements,
            type_parameters=self._type_parameters(node),
        )
        body = node.child_by_field_name("body")
        if body is not None:
            self._class_members(body, cls, fqn, ambient)
        scope.types.append(self._add(cls).id)
        return name, cls.id

    @staticmethod
    def _visibility(node: Node, name_node: Node | None) -> str:
        if name_node is not None and name_node.type == "private_property_identifier":
            return "private"
        modifier = next(
            (c for c in node.named_children if c.type == "accessibility_modifier"), None
        )
        return node_text(modifier) if modifier is not None else "public"

    def _class_members(
        self, body: Node, cls: TypeScriptClass, fqn: str, ambient: bool
    ) -> None:
        member_scope = _Scope(fqn=fqn, entity_id=cls.id)
        pending: list[Annotation] = []
        for member in body.named_children:
            if member.type == "decorator":
                pending.append(self._annotation(member))
                continue
            if member.type == "comment":
                continue
            leading, pending = pending, []
            if member.type in _FIELD_NODES:
                name_node = member.child_by_field_name(
                    "name"
                ) or member.child_by_field_name("property")
                cls.property_ids.append(
                    self._property(
                        member,
                        name_node,
                        member_scope,
                        self._visibility(member, name_node),
                        leading,
                    )
                )
            elif member.type == "method_definition":
                self._method(member, cls, member_scope, ambient, leading)
            elif member.type in _METHOD_SIGNATURE_NODES:
                _, entity_id = self._function(
                    member, member_scope, ambient, entity_type="METHOD"
                )
                function = (
                    self._context.entity_registry.get(entity_id)
                    if self._context
                    else None
                )
                if isinstance(function, TypeScriptFunction):
                    function.is_abstract = has_token(
                        member, "abstract"
                    ) or member.type.startswith("abstract")
                    function.is_static = has_token(member, "static")
                    function.is_optional = has_token(member, "?")
                    function.visibility = self._visibility(member, None)
                    function.annotations = [*leading, *self._decorators(member)]
                cls.method_ids.append(entity_id)

    def _property(
        self,
        node: Node,
        name_node: Node | None,
        scope: _Scope,
        visibility: str | None,
        leading: list[Annotation] | None = None,
    ) -> SymbolID:
        name = name_value(name_node)
        type_node = node.child_by_field_name("type")
        value = node.child_by_field_name("value")
        prop = TypeScriptProperty(
            parent_id=scope.entity_id,
            source_range=self._sr(node),
            variable_binding=SimpleBinding(name=name, fqn=f"{scope.fqn}.{name}"),
            value_range=self._sr(value) if value is not None else None,
            type_annotation=self._sr(type_node) if type_node is not None else None,
            visibility=visibility,
            is_static=has_token(node, "static"),
            is_readonly=has_token(node, "readonly"),
            is_optional=has_token(node, "?"),
            is_abstract=has_token(node, "abstract"),
            annotations=[*(leading or []), *self._decorators(node)],
        )
        return self._add(prop).id

    def _method(
        self,
        node: Node,
        cls: TypeScriptClass,
        scope: _Scope,
        ambient: bool,
        leading: list[Annotation],
    ) -> None:
        name_node = node.child_by_field_name("name")
        _, entity_id = self._function(node, scope, ambient, entity_type="METHOD")
        method = self._context.entity_registry.get(entity_id) if self._context else None
        if isinstance(method, TypeScriptFunction):
            method.is_static = has_token(node, "static")
            method.is_optional = has_token(node, "?")
            method.visibility = self._visibility(node, name_node)
            method.annotations = [*leading, *self._decorators(node)]
        cls.method_ids.append(entity_id)
        if not isinstance(method, TypeScriptFunction) or method.type != "CONSTRUCTOR":
            return
        parameters = node.child_by_field_name("parameters")
        for param in parameters.named_children if parameters is not None else []:
            modifier = next(
                (c for c in param.named_children if c.type == "accessibility_modifier"),
                None,
            )
            if modifier is None and not has_token(param, "readonly"):
                continue
            pattern = param.child_by_field_name("pattern")
            if pattern is None or pattern.type != "identifier":
                continue
            param_type = param.child_by_field_name("type")
            prop = TypeScriptProperty(
                parent_id=cls.id,
                source_range=self._sr(param),
                variable_binding=SimpleBinding(
                    name=node_text(pattern), fqn=f"{cls.fqn}.{node_text(pattern)}"
                ),
                value_range=None,
                type_annotation=self._sr(param_type)
                if param_type is not None
                else None,
                visibility=node_text(modifier) if modifier is not None else "public",
                is_readonly=has_token(param, "readonly"),
                is_optional=param.type == "optional_parameter",
            )
            cls.property_ids.append(self._add(prop).id)

    def _interface(
        self, node: Node, scope: _Scope, ambient: bool
    ) -> tuple[str, SymbolID]:
        name = node_text(node.child_by_field_name("name"))
        fqn = f"{scope.fqn}.{name}"
        extends_clause = next(
            (c for c in node.named_children if c.type == "extends_type_clause"), None
        )
        iface = TypeScriptInterface(
            name=name,
            fqn=fqn,
            parent_id=scope.entity_id,
            source_range=self._sr(node),
            docstring_range=self._docstring(node),
            visibility=None,
            is_ambient=ambient,
            extends=(
                [self._type_name(t) for t in extends_clause.named_children]
                if extends_clause is not None
                else []
            ),
            type_parameters=self._type_parameters(node),
        )
        body = node.child_by_field_name("body")
        member_scope = _Scope(fqn=fqn, entity_id=iface.id)
        for member in body.named_children if body is not None else []:
            if member.type == "property_signature":
                name_node = member.child_by_field_name("name")
                iface.property_ids.append(
                    self._property(member, name_node, member_scope, None)
                )
            elif member.type == "method_signature":
                _, entity_id = self._function(
                    member, member_scope, ambient, entity_type="METHOD"
                )
                function = (
                    self._context.entity_registry.get(entity_id)
                    if self._context
                    else None
                )
                if isinstance(function, TypeScriptFunction):
                    function.is_optional = has_token(member, "?")
                iface.method_ids.append(entity_id)
        scope.types.append(self._add(iface).id)
        return name, iface.id

    def _enum(self, node: Node, scope: _Scope, ambient: bool) -> tuple[str, SymbolID]:
        name = node_text(node.child_by_field_name("name"))
        fqn = f"{scope.fqn}.{name}"
        enum = TypeScriptEnum(
            name=name,
            fqn=fqn,
            parent_id=scope.entity_id,
            source_range=self._sr(node),
            docstring_range=self._docstring(node),
            visibility=None,
            is_const=has_token(node, "const"),
            is_ambient=ambient,
        )
        body = node.child_by_field_name("body")
        for member in body.named_children if body is not None else []:
            if member.type == "enum_assignment":
                member_name = string_value(member.child_by_field_name("name"))
                value = member.child_by_field_name("value")
            elif member.type in ("property_identifier", "string"):
                member_name = string_value(member)
                value = None
            else:
                continue
            entity = TypeScriptEnumMember(
                name=member_name,
                fqn=f"{fqn}.{member_name}",
                parent_id=enum.id,
                source_range=self._sr(member),
                value_range=self._sr(value) if value is not None else None,
            )
            enum.member_ids.append(self._add(entity).id)
        scope.types.append(self._add(enum).id)
        return name, enum.id

    def _type_alias(
        self, node: Node, scope: _Scope, ambient: bool
    ) -> tuple[str, SymbolID]:
        name = node_text(node.child_by_field_name("name"))
        value = node.child_by_field_name("value")
        alias = TypeScriptTypeAlias(
            name=name,
            fqn=f"{scope.fqn}.{name}",
            parent_id=scope.entity_id,
            source_range=self._sr(node),
            docstring_range=self._docstring(node),
            visibility=None,
            is_ambient=ambient,
            type_parameters=self._type_parameters(node),
            value_range=self._sr(value) if value is not None else None,
        )
        scope.types.append(self._add(alias).id)
        return name, alias.id

    def _namespace(
        self, node: Node, scope: _Scope, ambient: bool
    ) -> tuple[str, SymbolID]:
        name_node = node.child_by_field_name("name")
        body = node.child_by_field_name("body")
        if name_node is not None and name_node.type == "string":
            module_name = string_value(name_node)
            fqn = module_name
            if module_name.startswith(("./", "../")):
                target = posixpath.normpath(
                    posixpath.join(posixpath.dirname(self._module_path), module_name)
                )
                fqn = module_fqn_for_path(target)
                if dialect_for_path(target) is None and fqn.endswith("/index"):
                    fqn = fqn[: -len("/index")]
            namespace = TypeScriptNamespace(
                name=module_name,
                fqn=fqn,
                parent_id=scope.entity_id,
                source_range=self._sr(node),
                docstring_range=self._docstring(node),
                visibility=None,
                is_ambient=True,
                is_ambient_module=True,
            )
            self._fill_namespace(namespace, body, True)
            scope.types.append(self._add(namespace).id)
            return module_name, namespace.id
        return self._namespace_chain(
            node, _identifier_parts(name_node), body, scope, ambient
        )

    def _namespace_chain(
        self,
        node: Node,
        parts: list[str],
        body: Node | None,
        scope: _Scope,
        ambient: bool,
        end: Node | None = None,
    ) -> tuple[str, SymbolID]:
        namespace = TypeScriptNamespace(
            name=parts[0],
            fqn=f"{scope.fqn}.{parts[0]}",
            parent_id=scope.entity_id,
            source_range=self._span(node, end) if end is not None else self._sr(node),
            docstring_range=self._docstring(node),
            visibility=None,
            is_ambient=ambient,
        )
        if len(parts) > 1:
            inner_scope = _Scope(fqn=namespace.fqn, entity_id=namespace.id)
            self._namespace_chain(node, parts[1:], body, inner_scope, ambient, end)
            namespace.inner_type_ids = inner_scope.types
        else:
            self._fill_namespace(namespace, body, ambient)
        scope.types.append(self._add(namespace).id)
        return parts[0], namespace.id

    def _fill_namespace(
        self, namespace: TypeScriptNamespace, body: Node | None, ambient: bool
    ) -> None:
        inner = _Scope(fqn=namespace.fqn, entity_id=namespace.id)
        if body is not None:
            self._statements(body, inner, ambient)
        namespace.inner_type_ids = inner.types
        namespace.function_ids = inner.functions
        namespace.variable_ids = inner.variables
        namespace.import_stmt_ids = inner.imports
        namespace.export_ids = inner.exports
