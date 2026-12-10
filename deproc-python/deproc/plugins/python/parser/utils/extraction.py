from deproc.utils.tree_walk import first_child, iter_children
from tree_sitter import Node

from ..models import (
    Annotation,
    PythonConstant,
    PythonTypeAlias,
    Signature,
    SimpleBinding,
    SourceRange,
    SymbolID,
    UnpackFromEnd,
    UnpackItem,
    UnpackRest,
    UnpackStep,
    VariableDeclaration,
)
from .tree_sitter_python import create_source_range, node_text


def extract_docstring_range(
    node: Node, source_file_id: str | None = None
) -> SourceRange | None:
    if node.type == "module":
        body = node
    elif node.type in ("class_definition", "function_definition"):
        body = node.child_by_field_name("body")
    else:
        return None

    if not body:
        return None

    for child in iter_children(body):
        if child.type == "expression_statement":
            first_child_node = first_child(child)
            if first_child_node and first_child_node.type == "string":
                return create_source_range(first_child_node, source_id=source_file_id)
        elif child.type == "comment":
            continue
        else:
            break
    return None


def extract_decorator_details(
    decorated_node: Node, source_file_id: str | None = None
) -> list[Annotation]:
    decorators: list[Annotation] = []
    for child in iter_children(decorated_node):
        if child.type == "decorator":
            source_range = create_source_range(child, source_id=source_file_id)
            decorators.append(
                Annotation(name=node_text(child).strip(), source_range=source_range)
            )
    return decorators


def extract_signature(
    function_node: Node, source_file_id: str | None = None
) -> Signature:
    params_node = function_node.child_by_field_name("parameters")
    arguments_range = (
        create_source_range(params_node, source_id=source_file_id)
        if params_node
        else None
    )

    return_node = function_node.child_by_field_name("return_type")
    return_type_range = (
        create_source_range(return_node, source_id=source_file_id)
        if return_node
        else None
    )

    # Preferably use colon as end of signature
    colon_node = None
    for child in function_node.children:
        if child.type == ":":
            colon_node = child
            break

    end_point = (
        colon_node.end_point
        if colon_node
        else (
            return_node.end_point
            if return_node
            else (params_node.end_point if params_node else function_node.start_point)
        )
    )
    signature_range = SourceRange(
        lineno=function_node.start_point.row + 1,
        end_lineno=end_point.row + 1,
        col_offset=function_node.start_point.column,
        end_col_offset=end_point.column,
        source_id=source_file_id,
    )

    return Signature(
        signature_range=signature_range,
        arguments_range=arguments_range,
        return_type_range=return_type_range,
    )


def _select_variable_declaration_type(name: str) -> type[VariableDeclaration]:
    if name.isupper() and len(name) > 0:
        return PythonConstant
    return VariableDeclaration


_DESTRUCTURING_PATTERNS = ("pattern_list", "tuple_pattern", "list_pattern")
_LITERAL_SEQUENCES = ("expression_list", "tuple", "list")


def _elements(node: Node) -> list[Node]:
    return [
        child
        for child in node.named_children
        if child.type not in ("comment", "line_continuation")
    ]


def _assigned_value(node: Node) -> Node | None:
    value = node.child_by_field_name("right")
    while value is not None and value.type == "assignment":
        value = value.child_by_field_name("right")
    return value


def _literal_items(value: Node, target_count: int, starred: bool) -> list[Node] | None:
    while value.type == "parenthesized_expression" and len(_elements(value)) == 1:
        value = _elements(value)[0]
    if value.type not in _LITERAL_SEQUENCES:
        return None
    items = _elements(value)
    if any(item.type == "list_splat" for item in items):
        return None
    if len(items) == target_count or (starred and len(items) >= target_count - 1):
        return items
    return None


def _destructured_bindings(
    pattern: Node, value: Node | None, path: list[UnpackStep]
) -> list[tuple[Node, Node | None, list[UnpackStep]]]:
    targets = _elements(pattern)
    count = len(targets)
    star = next(
        (i for i, t in enumerate(targets) if t.type == "list_splat_pattern"), None
    )
    items = (
        _literal_items(value, count, star is not None)
        if value is not None and not path
        else None
    )
    bindings: list[tuple[Node, Node | None, list[UnpackStep]]] = []
    for position, target in enumerate(targets):
        if position == star:
            step: UnpackStep = UnpackRest(position, count - position - 1)
            target_value, target_path = value, [*path, step]
            target = _elements(target)[0]
        elif star is None or position < star:
            step = UnpackItem(position)
            target_value, target_path = value, [*path, step]
            if items is not None:
                target_value, target_path = items[position], []
        else:
            step = UnpackFromEnd(count - position)
            target_value, target_path = value, [*path, step]
            if items is not None:
                target_value, target_path = items[position - count], []
        if target.type == "identifier":
            bindings.append((target, target_value, target_path))
        elif target.type in _DESTRUCTURING_PATTERNS:
            bindings.extend(_destructured_bindings(target, target_value, target_path))
    return bindings


def collect_from_assignment_node(
    node: Node,
    parent_fqn: str | None,
    parent_id: SymbolID | None,
    source_file_id: str | None = None,
) -> list[VariableDeclaration]:
    variables: list[VariableDeclaration] = []

    source_range = create_source_range(node, source_id=source_file_id)

    left = node.child_by_field_name("left")
    name = node_text(left)

    if node.type == "assignment":
        if left and left.type in _DESTRUCTURING_PATTERNS:
            for identifier, value, value_path in _destructured_bindings(
                left, _assigned_value(node), []
            ):
                bound_name = node_text(identifier)
                variable_declaration_type = _select_variable_declaration_type(
                    bound_name
                )
                variables.append(
                    variable_declaration_type(
                        parent_id=parent_id,
                        variable_binding=SimpleBinding(
                            name=bound_name, fqn=f"{parent_fqn}.{bound_name}"
                        ),
                        source_range=create_source_range(
                            identifier, source_id=source_file_id
                        ),
                        value_range=(
                            create_source_range(value, source_id=source_file_id)
                            if value
                            else None
                        ),
                        value_path=value_path,
                        type_annotation=None,
                    )
                )

        elif left and left.type == "identifier":
            variable_binding = SimpleBinding(name=name, fqn=f"{parent_fqn}.{name}")

            right = _assigned_value(node)
            value_range = (
                create_source_range(right, source_id=source_file_id) if right else None
            )

            type_node = node.child_by_field_name("type")
            type_range = (
                create_source_range(type_node, source_id=source_file_id)
                if type_node
                else None
            )

            variable_declaration_type = _select_variable_declaration_type(name)
            variables.append(
                variable_declaration_type(
                    parent_id=parent_id,
                    type_annotation=type_range,
                    variable_binding=variable_binding,
                    source_range=source_range,
                    value_range=value_range,
                )
            )

    elif node.type == "annotated_assignment":
        if left and left.type == "identifier":
            variable_binding = SimpleBinding(name=name, fqn=f"{parent_fqn}.{name}")

            value_node = node.child_by_field_name("right")
            value_range = (
                create_source_range(value_node, source_id=source_file_id)
                if value_node
                else None
            )

            type_node = node.child_by_field_name("type")
            type_range = (
                create_source_range(type_node, source_id=source_file_id)
                if type_node
                else None
            )

            variable_declaration_type = _select_variable_declaration_type(name)
            variables.append(
                variable_declaration_type(
                    parent_id=parent_id,
                    variable_binding=variable_binding,
                    source_range=source_range,
                    value_range=value_range,
                    type_annotation=type_range,
                )
            )

    elif node.type == "type_alias_statement":
        name_node = node.child_by_field_name("name")
        value_node = node.child_by_field_name("value")
        if name_node:
            name = node_text(name_node)
            variable_binding = SimpleBinding(name=name, fqn=f"{parent_fqn}.{name}")
            value_range = (
                create_source_range(value_node, source_id=source_file_id)
                if value_node
                else None
            )

            variables.append(
                PythonTypeAlias(
                    parent_id=parent_id,
                    variable_binding=variable_binding,
                    source_range=source_range,
                    value_range=value_range,
                    type_annotation=None,
                )
            )

    return variables
