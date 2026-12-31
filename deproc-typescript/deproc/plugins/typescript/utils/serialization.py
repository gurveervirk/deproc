import dataclasses
import json
from typing import Any

from deproc.core.interfaces.parser.models import Entity, Signature

from ..linker.models import TypeScriptDirectory, TypeScriptPackage
from ..parser.models import (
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

TYPE_TO_CLASS: dict[str, type[Entity]] = {
    "TYPESCRIPT_MODULE": TypeScriptModule,
    "CLASS": TypeScriptClass,
    "INTERFACE": TypeScriptInterface,
    "ENUM": TypeScriptEnum,
    "ENUM_MEMBER": TypeScriptEnumMember,
    "TYPE_ALIAS": TypeScriptTypeAlias,
    "NAMESPACE": TypeScriptNamespace,
    "FUNCTION": TypeScriptFunction,
    "METHOD": TypeScriptFunction,
    "CONSTRUCTOR": TypeScriptFunction,
    "GETTER": TypeScriptFunction,
    "SETTER": TypeScriptFunction,
    "VARIABLE": TypeScriptVariable,
    "PROPERTY": TypeScriptProperty,
    "IMPORT": TypeScriptImport,
    "EXPORT": TypeScriptExport,
    "TYPESCRIPT_DIRECTORY": TypeScriptDirectory,
    "NPM_PACKAGE": TypeScriptPackage,
}

_SKIPPED_FIELDS = {"id", "parent_id", "source"}


def _flat_range(metadata: dict, prefix: str, source_range: SourceRange | None) -> None:
    if source_range is None:
        return
    metadata[f"{prefix}lineno"] = source_range.lineno
    metadata[f"{prefix}end_lineno"] = source_range.end_lineno
    metadata[f"{prefix}col_offset"] = source_range.col_offset
    metadata[f"{prefix}end_col_offset"] = source_range.end_col_offset


def _encode(value: Any) -> Any:
    if isinstance(value, SourceRange | Signature | Annotation | SimpleBinding):
        return dataclasses.asdict(value)
    if isinstance(value, list):
        return [_encode(item) for item in value]
    return value


def _decode_range(value: Any) -> SourceRange | None:
    return SourceRange(**value) if isinstance(value, dict) else None


def _decode(name: str, value: Any) -> Any:
    if name == "exports":
        return value
    if name == "signature":
        if not isinstance(value, dict):
            return None
        return Signature(
            signature_range=SourceRange(**value["signature_range"]),
            arguments_range=_decode_range(value.get("arguments_range")),
            return_type_range=_decode_range(value.get("return_type_range")),
        )
    if name == "annotations":
        return [
            Annotation(
                source_range=SourceRange(**item["source_range"]), name=item["name"]
            )
            for item in value or []
        ]
    if name == "variable_binding":
        return SimpleBinding(**value)
    if isinstance(value, dict) and "lineno" in value:
        return SourceRange(**value)
    return value


def _identity(entity: Entity) -> tuple[str, str, str] | None:
    if isinstance(entity, TypeScriptModule):
        return entity.fqn.rsplit("/", 1)[-1], entity.fqn, "TYPESCRIPT_MODULE"
    if isinstance(entity, TypeScriptDirectory):
        return entity.name, entity.fqn, "TYPESCRIPT_DIRECTORY"
    if isinstance(entity, TypeScriptPackage):
        return entity.name or entity.fqn, entity.fqn, "NPM_PACKAGE"
    if isinstance(entity, TypeScriptVariable | TypeScriptProperty):
        binding = entity.variable_binding
        if not isinstance(binding, SimpleBinding):
            return None
        return binding.name, binding.fqn, entity.type
    if isinstance(entity, TypeScriptImport):
        return (
            entity.local_name or entity.specifier,
            entity.fqn or entity.specifier,
            "IMPORT",
        )
    if isinstance(entity, TypeScriptExport):
        name = "*" if entity.exported_name is None else entity.exported_name
        return name, entity.fqn, "EXPORT"
    if isinstance(entity, TypeScriptEnumMember):
        return entity.name, entity.fqn, "ENUM_MEMBER"
    if isinstance(
        entity,
        TypeScriptClass
        | TypeScriptInterface
        | TypeScriptEnum
        | TypeScriptTypeAlias
        | TypeScriptNamespace
        | TypeScriptFunction,
    ):
        return entity.name, entity.fqn, entity.type
    return None


def entity_to_record(
    entity: Entity,
    language: str = "typescript",
    module_exports: dict[str, set[str]] | None = None,
    registry=None,
) -> dict | None:
    identity = _identity(entity)
    if identity is None:
        return None
    name, full_path, entity_type = identity
    metadata: dict[str, Any] = {}
    for f in dataclasses.fields(entity):
        if f.name in _SKIPPED_FIELDS:
            continue
        value = getattr(entity, f.name)
        if value is not None:
            metadata[f.name] = _encode(value)
    source_range = getattr(entity, "source_range", None)
    _flat_range(metadata, "", source_range)
    if source_range is not None:
        metadata["source_id"] = source_range.source_id
    if getattr(entity, "fqn", full_path) is not None:
        metadata["fqn"] = full_path
    _flat_range(metadata, "docstring_", getattr(entity, "docstring_range", None))
    signature = getattr(entity, "signature", None)
    if isinstance(signature, Signature):
        _flat_range(metadata, "signature_", signature.signature_range)
        _flat_range(metadata, "arguments_", signature.arguments_range)
        _flat_range(metadata, "return_type_", signature.return_type_range)
    _flat_range(metadata, "type_annotation_", getattr(entity, "type_annotation", None))
    if (
        isinstance(
            entity,
            TypeScriptClass
            | TypeScriptInterface
            | TypeScriptFunction
            | TypeScriptProperty,
        )
        and entity.annotations
    ):
        metadata["annotations"] = [a.name for a in entity.annotations]
        metadata["annotation_details"] = _encode(entity.annotations)
    return {
        "id": entity.id,
        "language": language,
        "full_path": full_path,
        "name": name,
        "type": entity_type,
        "metadata_json": json.dumps(metadata, default=str),
        "parent_id": entity.parent_id,
    }


def record_to_entity(record: dict) -> Entity | None:
    entity_class = TYPE_TO_CLASS.get(record["type"])
    if entity_class is None:
        return None
    metadata = json.loads(record["metadata_json"])
    if "annotation_details" in metadata:
        metadata["annotations"] = metadata["annotation_details"]
    kwargs: dict[str, Any] = {"id": record["id"], "parent_id": record.get("parent_id")}
    for f in dataclasses.fields(entity_class):
        if f.name in ("id", "parent_id"):
            continue
        if f.name == "source":
            kwargs["source"] = ""
        elif f.name == "type":
            kwargs["type"] = record["type"]
        elif f.name in metadata:
            kwargs[f.name] = _decode(f.name, metadata[f.name])
        elif (
            f.default is dataclasses.MISSING
            and f.default_factory is dataclasses.MISSING
        ):
            kwargs[f.name] = None
    return entity_class(**kwargs)
