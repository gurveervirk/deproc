import codecs
import io
import logging
import os
import re
import tokenize
import warnings

from deproc.core.context import Context
from deproc.core.interfaces import SourceParser
from deproc.utils.tree_walk import first_child, iter_children
from tree_sitter import Node, Query, QueryCursor

from .models import (
    Annotation,
    ControlFlowBlock,
    ControlFlowGroup,
    PythonClass,
    PythonFunctionLike,
    PythonImportAlias,
    PythonImportStatement,
    PythonModule,
    SourceRange,
    SymbolID,
)
from .utils.extraction import (
    collect_from_assignment_node,
    extract_decorator_details,
    extract_docstring_range,
    extract_signature,
)
from .utils.misc import visibility_from_name
from .utils.tree_sitter_python import (
    create_source_range,
    get_python_language,
    get_python_parser,
    node_text,
)

logger = logging.getLogger(__name__)

_ASCII_PROBE = bytes(range(128)) + b"\\n\\u0041+-~{}"


class PythonSourceParser(SourceParser):
    def __init__(self):
        self._parser = get_python_parser()
        self._language = get_python_language()
        self._current_source_file_id: str | None = None

        self.all_exports_query = Query(
            self._language,
            """
            (expression_statement
                (assignment
                    left: (identifier) @all_name (#eq? @all_name "__all__")
                    right: [(list) (tuple)] @all_values
                )
            )""",
        )
        self.all_assignment_query = Query(
            self._language,
            """
            (expression_statement
                (assignment
                    left: (identifier) @all_name
                )
            )""",
        )

    def _sr(self, node: Node) -> SourceRange:
        return create_source_range(node, source_id=self._current_source_file_id)

    def _compute_fqn(self, file_path: str, context: Context) -> str:
        base_path = context.base_path
        relative_path = os.path.relpath(file_path, base_path)
        without_extension = os.path.splitext(relative_path)[0]
        fqn = without_extension.replace(os.sep, ".")
        filename = os.path.basename(file_path)
        if filename in ("__init__.py", "__init__.pyi") and fqn.endswith(".__init__"):
            fqn = fqn[: -len(".__init__")]
        return fqn

    def parse_file(self, path: str, context: Context) -> PythonModule:
        if not os.path.exists(path):
            raise FileNotFoundError(f"File not found: {path}")

        if not path.endswith((".py", ".pyi")):
            raise ValueError(f"Unsupported file extension for Python parser: {path}")

        with open(path, "rb") as f:
            source, problems = decode_source(f.read())
        if problems:
            logger.warning(
                "source file %s could not be decoded (%s); undecodable bytes replaced",
                path,
                "; ".join(problems),
            )
        tree = self._parser.parse(source.encode("utf-8"))
        root_node = tree.root_node

        docstring_range = extract_docstring_range(root_node)

        relative_path = os.path.relpath(path, context.base_path).replace("\\", "/")
        parent_fqn = self._compute_fqn(path, context)

        source_file = PythonModule(
            fqn=parent_fqn,
            path=relative_path,
            source_root_id=context.source_root_id,
            docstring_range=docstring_range,
            source=source,
        )

        self._current_source_file_id = source_file.id
        source_file.type_ids = self._extract_classes(
            root_node, context, parent_id=source_file.id, parent_fqn=parent_fqn
        )
        source_file.function_ids = self._extract_functions(
            root_node,
            context,
            type="FUNCTION",
            parent_id=source_file.id,
            parent_fqn=parent_fqn,
        )
        source_file.variable_ids = self._extract_variables(
            root_node, context, parent_id=source_file.id, parent_fqn=parent_fqn
        )
        source_file.import_stmt_ids = self._extract_import_statements(
            root_node, context, parent_id=source_file.id, module_fqn=parent_fqn
        )
        source_file.all_exports, source_file.exports_dynamic = (
            self._extract_all_export_state(root_node)
        )
        source_file.control_flow_group_ids = self._extract_control_flow_groups(
            root_node, context, parent_id=source_file.id, parent_fqn=parent_fqn
        )

        context.entity_registry.add(source_file)
        return source_file

    def _extract_classes(
        self,
        root: Node,
        context: Context,
        parent_id: SymbolID | None = None,
        parent_fqn: str | None = None,
    ) -> list[SymbolID]:
        return self._traverse_block_for_classes(root, context, parent_id, parent_fqn)

    def _traverse_block_for_classes(
        self,
        block_node: Node,
        context: Context,
        parent_id: SymbolID | None = None,
        parent_fqn: str | None = None,
    ) -> list[SymbolID]:
        class_ids = []

        for child in iter_children(block_node):
            if child.type == "class_definition":
                class_ids.append(
                    self._process_class_node(child, [], context, parent_id, parent_fqn)
                )
            elif child.type == "decorated_definition":
                definition = child.child_by_field_name("definition")
                if definition and definition.type == "class_definition":
                    decorator_details = extract_decorator_details(
                        child, source_file_id=self._current_source_file_id
                    )
                    class_ids.append(
                        self._process_class_node(
                            definition,
                            decorator_details,
                            context,
                            parent_id,
                            parent_fqn,
                        )
                    )

        return class_ids

    def _process_class_node(
        self,
        node: Node,
        decorator_details: list[Annotation],
        context: Context,
        parent_id: SymbolID | None = None,
        parent_fqn: str | None = None,
    ) -> SymbolID:
        source_range = self._sr(node)
        name_node = node.child_by_field_name("name")
        name = node_text(name_node)

        bases_node = node.child_by_field_name("superclasses")
        bases = []
        if bases_node:
            bases = [
                node_text(part)
                for part in iter_children(bases_node)
                if part.type not in (",", "(", ")")
            ]

        docstring_range = extract_docstring_range(
            node, source_file_id=self._current_source_file_id
        )

        cls_fqn = f"{parent_fqn}.{name}" if parent_fqn else name
        body_node = node.child_by_field_name("body")

        cls_obj = PythonClass(
            fqn=cls_fqn,
            parent_id=parent_id,
            name=name,
            source_range=source_range,
            docstring_range=docstring_range,
            annotations=decorator_details,
            inherits=bases,
            visibility=visibility_from_name(name),
        )

        cls_obj.method_ids = (
            self._extract_functions(
                body_node,
                context,
                type="METHOD",
                parent_id=cls_obj.id,
                parent_fqn=cls_fqn,
            )
            if body_node
            else []
        )
        cls_obj.inner_type_ids = (
            self._traverse_block_for_classes(
                body_node, context, parent_id=cls_obj.id, parent_fqn=cls_fqn
            )
            if body_node
            else []
        )
        cls_obj.property_ids = (
            self._extract_variables(
                body_node, context, parent_id=cls_obj.id, parent_fqn=cls_fqn
            )
            if body_node
            else []
        )
        context.entity_registry.add(cls_obj)
        return cls_obj.id

    def _extract_functions(
        self,
        block_node: Node,
        context: Context,
        type: str = "FUNCTION",
        parent_id: SymbolID | None = None,
        parent_fqn: str | None = None,
    ) -> list[SymbolID]:
        function_ids: list[SymbolID] = []
        if not block_node:
            return function_ids

        for child in iter_children(block_node):
            if child.type == "function_definition":
                function_ids.append(
                    self._process_function_node(
                        child, [], context, type, parent_id, parent_fqn
                    )
                )
            elif child.type == "decorated_definition":
                definition = child.child_by_field_name("definition")
                if definition and definition.type == "function_definition":
                    decorator_details = extract_decorator_details(
                        child, source_file_id=self._current_source_file_id
                    )
                    function_ids.append(
                        self._process_function_node(
                            definition,
                            decorator_details,
                            context,
                            type,
                            parent_id,
                            parent_fqn,
                        )
                    )
        return function_ids

    def _process_function_node(
        self,
        node: Node,
        decorator_details: list[Annotation],
        context: Context,
        type: str = "FUNCTION",
        parent_id: SymbolID | None = None,
        parent_fqn: str | None = None,
    ) -> SymbolID:
        source_range = self._sr(node)
        name_node = node.child_by_field_name("name")
        name = node_text(name_node)

        docstring_range = extract_docstring_range(
            node, source_file_id=self._current_source_file_id
        )
        signature = extract_signature(node, source_file_id=self._current_source_file_id)

        func_fqn = f"{parent_fqn}.{name}" if parent_fqn else name

        func_obj = PythonFunctionLike(
            fqn=func_fqn,
            parent_id=parent_id,
            name=name,
            type=type,
            source_range=source_range,
            docstring_range=docstring_range,
            signature=signature,
            annotations=decorator_details,
            visibility=visibility_from_name(name),
        )
        context.entity_registry.add(func_obj)
        return func_obj.id

    def _extract_variables(
        self,
        block_node: Node,
        context: Context,
        parent_id: SymbolID | None = None,
        parent_fqn: str | None = None,
    ) -> list[SymbolID]:
        variable_ids: list[SymbolID] = []

        for child in iter_children(block_node):
            if child.type == "expression_statement":
                inner = first_child(child)
                if inner:
                    for v in collect_from_assignment_node(
                        node=inner,
                        parent_fqn=parent_fqn,
                        parent_id=parent_id,
                        source_file_id=self._current_source_file_id,
                    ):
                        context.entity_registry.add(v)
                        variable_ids.append(v.id)
                continue
            for v in collect_from_assignment_node(
                node=child,
                parent_fqn=parent_fqn,
                parent_id=parent_id,
                source_file_id=self._current_source_file_id,
            ):
                context.entity_registry.add(v)
                variable_ids.append(v.id)

        return variable_ids

    def _extract_all_exports(self, root: Node) -> list[str] | None:
        cursor = QueryCursor(self.all_exports_query)
        captures_dict = cursor.captures(root)
        for name, nodes in captures_dict.items():
            if name != "all_values":
                continue
            for node in nodes:
                exports = []
                for child in iter_children(node):
                    if child.type == "string":
                        exports.append(node_text(child).strip().strip('"').strip("'"))
                return exports
        return None

    def _extract_all_export_state(self, root: Node) -> tuple[list[str] | None, bool]:
        exports = self._extract_all_exports(root)
        if exports is not None:
            captures = QueryCursor(self.all_exports_query).captures(root)
            for node in captures.get("all_values", []):
                if any(
                    child.type not in ("string", ",", "(", ")", "[", "]")
                    for child in iter_children(node)
                ):
                    return None, True
            return exports, False
        captures = QueryCursor(self.all_assignment_query).captures(root)
        if any(
            name == "all_name" and any(node_text(node) == "__all__" for node in nodes)
            for name, nodes in captures.items()
        ):
            return None, True
        return None, False

    def _process_import_statement(
        self,
        node: Node,
        context: Context,
        parent_id: SymbolID | None = None,
        module_fqn: str | None = None,
    ) -> SymbolID:
        source_range = self._sr(node)
        alias_ids = []

        import_stmt = PythonImportStatement(
            type="generic_import",
            parent_id=parent_id,
            source_range=source_range,
            path="",
            wildcard=False,
        )

        for child in iter_children(node):
            if child.type == "dotted_name":
                import_path = node_text(child)
                binding_name = import_path.split(".", 1)[0]
                child_source_range = self._sr(child)
                import_alias = PythonImportAlias(
                    name=import_path,
                    alias=None,
                    parent_id=import_stmt.id,
                    source_range=child_source_range,
                    fqn=f"{module_fqn}.{binding_name}" if module_fqn else None,
                    import_path=import_path,
                )
                context.entity_registry.add(import_alias)
                alias_ids.append(import_alias.id)
                if not import_stmt.path:
                    import_stmt.path = import_path

            elif child.type == "aliased_import":
                name_node = child.child_by_field_name("name")
                alias_node = child.child_by_field_name("alias")
                child_source_range = self._sr(name_node) if name_node else source_range
                if name_node:
                    import_path = node_text(name_node)
                    binding_name = (
                        node_text(alias_node)
                        if alias_node
                        else import_path.split(".", 1)[0]
                    )
                    import_alias = PythonImportAlias(
                        name=import_path,
                        alias=node_text(alias_node) if alias_node else None,
                        parent_id=import_stmt.id,
                        source_range=child_source_range,
                        fqn=f"{module_fqn}.{binding_name}" if module_fqn else None,
                        import_path=import_path,
                    )
                    context.entity_registry.add(import_alias)
                    alias_ids.append(import_alias.id)
                    if not import_stmt.path:
                        import_stmt.path = import_path

        import_stmt.name_ids = alias_ids
        context.entity_registry.add(import_stmt)
        return import_stmt.id

    def _process_import_from_statement(
        self,
        node: Node,
        context: Context,
        parent_id: SymbolID | None = None,
        module_fqn: str | None = None,
    ) -> SymbolID:
        source_range = self._sr(node)
        module_node = node.child_by_field_name("module_name")
        module_name = node_text(module_node) if module_node else ""

        alias_ids: list[SymbolID] = []

        import_stmt = PythonImportStatement(
            type="from_import",
            parent_id=parent_id,
            source_range=source_range,
            path=module_name,
            wildcard=False,
        )

        for child in iter_children(node):
            if child.type == "wildcard_import":
                import_stmt.wildcard = True

            elif child.type == "dotted_name":
                if child != module_node:
                    import_alias = PythonImportAlias(
                        name=node_text(child),
                        alias=None,
                        parent_id=import_stmt.id,
                        source_range=self._sr(child),
                        fqn=f"{module_fqn}.{node_text(child)}" if module_fqn else None,
                        import_path=None,
                    )
                    context.entity_registry.add(import_alias)
                    alias_ids.append(import_alias.id)

            elif child.type == "aliased_import":
                name_node = child.child_by_field_name("name")
                alias_node = child.child_by_field_name("alias")
                child_source_range = self._sr(name_node) if name_node else source_range
                if name_node:
                    alias_name = (
                        node_text(alias_node) if alias_node else node_text(name_node)
                    )
                    import_alias = PythonImportAlias(
                        name=node_text(name_node),
                        alias=node_text(alias_node) if alias_node else None,
                        parent_id=import_stmt.id,
                        source_range=child_source_range,
                        fqn=f"{module_fqn}.{alias_name}" if module_fqn else None,
                        import_path=None,
                    )
                    context.entity_registry.add(import_alias)
                    alias_ids.append(import_alias.id)

        import_stmt.name_ids = alias_ids
        context.entity_registry.add(import_stmt)
        return import_stmt.id

    def _extract_import_statements(
        self,
        root: Node,
        context: Context,
        parent_id: SymbolID | None = None,
        module_fqn: str | None = None,
    ) -> list[SymbolID]:
        import_stmt_ids: list[SymbolID] = []

        for child in iter_children(root):
            if child.type == "import_statement":
                import_stmt_id = self._process_import_statement(
                    child, context, parent_id, module_fqn
                )
                import_stmt_ids.append(import_stmt_id)

            elif child.type == "import_from_statement":
                import_stmt_id = self._process_import_from_statement(
                    child, context, parent_id, module_fqn
                )
                import_stmt_ids.append(import_stmt_id)

        return import_stmt_ids

    def _extract_control_flow_groups(
        self,
        block_node: Node,
        context: Context,
        parent_id: SymbolID | None = None,
        parent_fqn: str | None = None,
    ) -> list[SymbolID]:
        group_ids: list[SymbolID] = []

        if not block_node:
            return group_ids

        for child in iter_children(block_node):
            if child.type == "if_statement":
                grp = ControlFlowGroup(
                    parent_id=parent_id,
                    group_type="if_statement",
                    source_range=self._sr(child),
                )
                grp.block_ids = self._process_if_node(
                    child, context, parent_id=grp.id, parent_fqn=parent_fqn
                )
                context.entity_registry.add(grp)
                group_ids.append(grp.id)

            elif child.type == "try_statement":
                grp = ControlFlowGroup(
                    parent_id=parent_id,
                    group_type="try_statement",
                    source_range=self._sr(child),
                )
                grp.block_ids = self._process_try_node(
                    child, context, parent_id=grp.id, parent_fqn=parent_fqn
                )
                context.entity_registry.add(grp)
                group_ids.append(grp.id)

        return group_ids

    def _process_if_node(
        self,
        node: Node,
        context: Context,
        parent_id: SymbolID | None = None,
        parent_fqn: str | None = None,
    ) -> list[SymbolID]:
        result_ids: list[SymbolID] = []
        source_range = self._sr(node)

        condition_node = node.child_by_field_name("condition")
        condition_range = self._sr(condition_node) if condition_node else None

        consequence_node = node.child_by_field_name("consequence")
        if consequence_node:
            blk = ControlFlowBlock(
                parent_id=parent_id,
                branch="if",
                source_range=source_range,
                condition_range=condition_range,
            )

            blk.import_stmt_ids = self._extract_import_statements(
                consequence_node, context, parent_id=blk.id, module_fqn=parent_fqn
            )
            blk.type_ids = self._traverse_block_for_classes(
                consequence_node, context, parent_id=blk.id, parent_fqn=parent_fqn
            )
            blk.function_ids = self._extract_functions(
                consequence_node,
                context,
                type="FUNCTION",
                parent_id=blk.id,
                parent_fqn=parent_fqn,
            )
            blk.variable_ids = self._extract_variables(
                consequence_node, context, parent_id=blk.id, parent_fqn=parent_fqn
            )
            blk.nested_group_ids = self._extract_control_flow_groups(
                consequence_node, context, parent_id=blk.id, parent_fqn=parent_fqn
            )

            context.entity_registry.add(blk)
            result_ids.append(blk.id)

        for child in iter_children(node):
            if child.type == "elif_clause":
                alt_cond_node = child.child_by_field_name("condition")
                alt_cond_range = self._sr(alt_cond_node) if alt_cond_node else None
                alt_body = child.child_by_field_name("consequence")
                if alt_body:
                    blk = ControlFlowBlock(
                        parent_id=parent_id,
                        branch="elif",
                        source_range=self._sr(child),
                        condition_range=alt_cond_range,
                    )

                    blk.import_stmt_ids = self._extract_import_statements(
                        alt_body, context, parent_id=blk.id, module_fqn=parent_fqn
                    )
                    blk.type_ids = self._traverse_block_for_classes(
                        alt_body, context, parent_id=blk.id, parent_fqn=parent_fqn
                    )
                    blk.function_ids = self._extract_functions(
                        alt_body,
                        context,
                        type="FUNCTION",
                        parent_id=blk.id,
                        parent_fqn=parent_fqn,
                    )
                    blk.variable_ids = self._extract_variables(
                        alt_body, context, parent_id=blk.id, parent_fqn=parent_fqn
                    )
                    blk.nested_group_ids = self._extract_control_flow_groups(
                        alt_body, context, parent_id=blk.id, parent_fqn=parent_fqn
                    )

                    context.entity_registry.add(blk)
                    result_ids.append(blk.id)

            elif child.type == "else_clause":
                alt_body = child.child_by_field_name("body")
                if alt_body:
                    blk = ControlFlowBlock(
                        parent_id=parent_id,
                        branch="else",
                        source_range=self._sr(child),
                        condition_range=None,
                    )

                    blk.import_stmt_ids = self._extract_import_statements(
                        alt_body, context, parent_id=blk.id, module_fqn=parent_fqn
                    )
                    blk.type_ids = self._traverse_block_for_classes(
                        alt_body, context, parent_id=blk.id, parent_fqn=parent_fqn
                    )
                    blk.function_ids = self._extract_functions(
                        alt_body,
                        context,
                        type="FUNCTION",
                        parent_id=blk.id,
                        parent_fqn=parent_fqn,
                    )
                    blk.variable_ids = self._extract_variables(
                        alt_body, context, parent_id=blk.id, parent_fqn=parent_fqn
                    )
                    blk.nested_group_ids = self._extract_control_flow_groups(
                        alt_body, context, parent_id=blk.id, parent_fqn=parent_fqn
                    )

                    context.entity_registry.add(blk)
                    result_ids.append(blk.id)

        return result_ids

    def _process_try_node(
        self,
        node: Node,
        context: Context,
        parent_id: SymbolID | None = None,
        parent_fqn: str | None = None,
    ) -> list[SymbolID]:
        result_ids: list[SymbolID] = []
        source_range = self._sr(node)
        body_node = node.child_by_field_name("body")
        if body_node:
            blk = ControlFlowBlock(
                parent_id=parent_id,
                branch="try",
                source_range=source_range,
                condition_range=None,
            )

            blk.import_stmt_ids = self._extract_import_statements(
                body_node, context, parent_id=blk.id, module_fqn=parent_fqn
            )
            blk.type_ids = self._traverse_block_for_classes(
                body_node, context, parent_id=blk.id, parent_fqn=parent_fqn
            )
            blk.function_ids = self._extract_functions(
                body_node,
                context,
                type="FUNCTION",
                parent_id=blk.id,
                parent_fqn=parent_fqn,
            )
            blk.variable_ids = self._extract_variables(
                body_node, context, parent_id=blk.id, parent_fqn=parent_fqn
            )
            blk.nested_group_ids = self._extract_control_flow_groups(
                body_node, context, parent_id=blk.id, parent_fqn=parent_fqn
            )

            context.entity_registry.add(blk)
            result_ids.append(blk.id)

        for child in iter_children(node):
            if child.type in ("except_clause", "except_group_clause"):
                body = child.child_by_field_name("body")
                if body:
                    condition_node = child.child_by_field_name("condition")
                    condition_range = (
                        self._sr(condition_node) if condition_node else None
                    )
                    blk = ControlFlowBlock(
                        parent_id=parent_id,
                        branch="except",
                        source_range=self._sr(child),
                        condition_range=condition_range,
                    )

                    blk.import_stmt_ids = self._extract_import_statements(
                        body, context, parent_id=blk.id, module_fqn=parent_fqn
                    )
                    blk.type_ids = self._traverse_block_for_classes(
                        body, context, parent_id=blk.id, parent_fqn=parent_fqn
                    )
                    blk.function_ids = self._extract_functions(
                        body,
                        context,
                        type="FUNCTION",
                        parent_id=blk.id,
                        parent_fqn=parent_fqn,
                    )
                    blk.variable_ids = self._extract_variables(
                        body, context, parent_id=blk.id, parent_fqn=parent_fqn
                    )
                    blk.nested_group_ids = self._extract_control_flow_groups(
                        body, context, parent_id=blk.id, parent_fqn=parent_fqn
                    )

                    context.entity_registry.add(blk)
                    result_ids.append(blk.id)

            elif child.type == "else_clause":
                alt_body = child.child_by_field_name("body")
                if alt_body:
                    blk = ControlFlowBlock(
                        parent_id=parent_id,
                        branch="else",
                        source_range=self._sr(child),
                        condition_range=None,
                    )

                    blk.import_stmt_ids = self._extract_import_statements(
                        alt_body, context, parent_id=blk.id, module_fqn=parent_fqn
                    )
                    blk.type_ids = self._traverse_block_for_classes(
                        alt_body, context, parent_id=blk.id, parent_fqn=parent_fqn
                    )
                    blk.function_ids = self._extract_functions(
                        alt_body,
                        context,
                        type="FUNCTION",
                        parent_id=blk.id,
                        parent_fqn=parent_fqn,
                    )
                    blk.variable_ids = self._extract_variables(
                        alt_body, context, parent_id=blk.id, parent_fqn=parent_fqn
                    )
                    blk.nested_group_ids = self._extract_control_flow_groups(
                        alt_body, context, parent_id=blk.id, parent_fqn=parent_fqn
                    )

                    context.entity_registry.add(blk)
                    result_ids.append(blk.id)

            elif child.type == "finally_clause":
                fin_body = None
                for cc in iter_children(child):
                    if cc.type == "block":
                        fin_body = cc
                if fin_body:
                    blk = ControlFlowBlock(
                        parent_id=parent_id,
                        branch="finally",
                        source_range=self._sr(child),
                        condition_range=None,
                    )

                    blk.import_stmt_ids = self._extract_import_statements(
                        fin_body, context, parent_id=blk.id, module_fqn=parent_fqn
                    )
                    blk.type_ids = self._traverse_block_for_classes(
                        fin_body, context, parent_id=blk.id, parent_fqn=parent_fqn
                    )
                    blk.function_ids = self._extract_functions(
                        fin_body,
                        context,
                        type="FUNCTION",
                        parent_id=blk.id,
                        parent_fqn=parent_fqn,
                    )
                    blk.variable_ids = self._extract_variables(
                        fin_body, context, parent_id=blk.id, parent_fqn=parent_fqn
                    )
                    blk.nested_group_ids = self._extract_control_flow_groups(
                        fin_body, context, parent_id=blk.id, parent_fqn=parent_fqn
                    )

                    context.entity_registry.add(blk)
                    result_ids.append(blk.id)

        return result_ids


def decode_source(source_bytes: bytes) -> tuple[str, list[str]]:
    """Return the text of a Python source file and any decoding problems.

    UTF-8 files are read unchanged. Otherwise the PEP 263 encoding declaration
    is used when it names an ASCII-compatible text codec, and bytes that
    cannot be decoded are replaced; each fallback or replacement is described
    in the returned problems.
    """
    try:
        return source_bytes.decode("utf-8"), []
    except UnicodeDecodeError:
        pass
    problems: list[str] = []
    try:
        encoding = _declared_encoding(source_bytes)
    except (SyntaxError, LookupError, UnicodeError) as error:
        encoding = "utf-8"
        problems.append(str(error))
    if not _is_ascii_compatible(encoding):
        problems.append(f"{encoding} is not an ASCII-compatible text encoding")
        encoding = "utf-8"
    try:
        source = source_bytes.decode(encoding)
    except UnicodeError as error:
        problems.append(str(error))
        try:
            source = source_bytes.decode(encoding, errors="replace")
        except UnicodeError:
            source = source_bytes.decode("utf-8", errors="replace")
    return source, problems


def _declared_encoding(source_bytes: bytes) -> str:
    try:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(source_bytes).readline)
    except SyntaxError:
        if source_bytes.startswith(codecs.BOM_UTF8):
            raise
        head = b"".join(source_bytes.splitlines(keepends=True)[:2])
        masked = re.sub(rb"[\x80-\xff]", b"?", head)
        encoding, _ = tokenize.detect_encoding(io.BytesIO(masked).readline)
    return encoding


def _is_ascii_compatible(encoding: str) -> bool:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return _ASCII_PROBE.decode(encoding) == _ASCII_PROBE.decode("ascii")
    except (LookupError, UnicodeError):
        return False
