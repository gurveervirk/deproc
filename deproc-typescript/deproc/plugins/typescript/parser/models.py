from dataclasses import dataclass, field

from deproc.core.interfaces.parser.models import (
    Annotation,
    Entity,
    FunctionLike,
    ImportStatement,
    SimpleBinding,
    SourceFile,
    SourceRange,
    SymbolID,
    TypeDefinition,
    VariableDeclaration,
)

__all__ = [
    "Annotation",
    "SimpleBinding",
    "TsClass",
    "TsEnum",
    "TsEnumMember",
    "TsExport",
    "TsFunction",
    "TsImport",
    "TsInterface",
    "TsModule",
    "TsNamespace",
    "TsProperty",
    "TsTypeAlias",
    "TsVariable",
]


@dataclass(kw_only=True)
class TsModule(SourceFile):
    fqn: str
    dialect: str
    is_declaration_file: bool = False
    module_kind: str = "script"
    has_syntax_errors: bool = False
    export_ids: list[SymbolID] = field(default_factory=list)


@dataclass(kw_only=True)
class TsClass(TypeDefinition):
    type: str = field(default="CLASS")
    is_abstract: bool = False
    is_ambient: bool = False
    extends: str | None = None
    implements: list[str] = field(default_factory=list)
    type_parameters: list[str] = field(default_factory=list)


@dataclass(kw_only=True)
class TsInterface(TypeDefinition):
    type: str = field(default="INTERFACE")
    is_ambient: bool = False
    extends: list[str] = field(default_factory=list)
    type_parameters: list[str] = field(default_factory=list)


@dataclass(kw_only=True)
class TsEnum(TypeDefinition):
    type: str = field(default="ENUM")
    is_const: bool = False
    is_ambient: bool = False
    member_ids: list[SymbolID] = field(default_factory=list)


@dataclass(kw_only=True)
class TsEnumMember(Entity):
    name: str
    fqn: str
    source_range: SourceRange
    value_range: SourceRange | None = None


@dataclass(kw_only=True)
class TsTypeAlias(TypeDefinition):
    type: str = field(default="TYPE_ALIAS")
    is_ambient: bool = False
    type_parameters: list[str] = field(default_factory=list)
    value_range: SourceRange | None = None


@dataclass(kw_only=True)
class TsNamespace(TypeDefinition):
    type: str = field(default="NAMESPACE")
    is_ambient: bool = False
    is_ambient_module: bool = False
    function_ids: list[SymbolID] = field(default_factory=list)
    variable_ids: list[SymbolID] = field(default_factory=list)
    import_stmt_ids: list[SymbolID] = field(default_factory=list)
    export_ids: list[SymbolID] = field(default_factory=list)


@dataclass(kw_only=True)
class TsFunction(FunctionLike):
    is_async: bool = False
    is_generator: bool = False
    is_static: bool = False
    is_abstract: bool = False
    is_ambient: bool = False
    is_optional: bool = False
    has_body: bool = True
    visibility: str | None = None
    type_parameters: list[str] = field(default_factory=list)
    annotations: list[Annotation] = field(default_factory=list)


@dataclass(kw_only=True)
class TsVariable(VariableDeclaration):
    is_ambient: bool = False


@dataclass(kw_only=True)
class TsProperty(VariableDeclaration):
    type: str = field(default="PROPERTY")
    visibility: str | None = None
    is_static: bool = False
    is_readonly: bool = False
    is_optional: bool = False
    is_abstract: bool = False
    annotations: list[Annotation] = field(default_factory=list)


@dataclass(kw_only=True)
class TsImport(ImportStatement):
    type: str = field(default="IMPORT")
    fqn: str | None = None
    specifier: str
    import_kind: str
    imported_name: str | None = None
    local_name: str | None = None
    is_type_only: bool = False


@dataclass(kw_only=True)
class TsExport(Entity):
    fqn: str
    source_range: SourceRange
    export_kind: str
    exported_name: str | None = None
    local_name: str | None = None
    specifier: str | None = None
    target_id: SymbolID | None = None
    value_range: SourceRange | None = None
    is_type_only: bool = False
