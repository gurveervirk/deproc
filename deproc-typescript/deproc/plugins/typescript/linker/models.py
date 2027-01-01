from dataclasses import dataclass, field
from typing import Any

from deproc.core.interfaces.parser.models import Node, SymbolID


@dataclass(kw_only=True)
class TypeScriptDirectory(Node):
    fqn: str
    name: str
    subdirectory_ids: list[SymbolID] = field(default_factory=list)
    module_ids: list[SymbolID] = field(default_factory=list)
    index_module_ids: list[SymbolID] = field(default_factory=list)
    package_id: SymbolID | None = None
    manifest_path: str | None = None
    manifest_is_valid: bool | None = None
    module_type: str | None = None
    types: str | None = None
    typings: str | None = None
    main: str | None = None
    exports: Any = None


@dataclass(kw_only=True)
class TypeScriptPackage(Node):
    fqn: str
    name: str | None = None
    version: str | None = None
    module_type: str | None = None
    types: str | None = None
    typings: str | None = None
    main: str | None = None
    exports: Any = None
    is_valid: bool = True
    directory_id: SymbolID | None = None
    module_ids: list[SymbolID] = field(default_factory=list)
