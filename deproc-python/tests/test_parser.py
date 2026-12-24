"""Tests for Python parser."""

import tempfile as tf
from types import SimpleNamespace

import pytest
from deproc.core.context import Context
from deproc.plugins.python.parser import PythonSourceParser, decode_source
from deproc.plugins.python.parser.models import (
    PythonClass,
    PythonConstant,
    SimpleBinding,
    VariableDeclaration,
)

parser = PythonSourceParser()
context = Context()


def _create_temp_file(content: str) -> str:
    """Create a temporary file with the given content."""
    import tempfile

    with tempfile.NamedTemporaryFile(delete=False, mode="w", suffix=".py") as tmp:
        tmp.write(content)
        return tmp.name


class TestParser:
    """Test Python source parsing."""

    def test_parse_simple_function(self):
        """Parse simple function definition."""
        code = """
def hello(name: str) -> str:
    return f"Hello {name}"
"""
        temp_file = _create_temp_file(code)
        ast = parser.parse_file(temp_file, context)
        assert ast is not None

    def test_parse_class(self):
        """Parse class definition."""
        code = """
class MyClass:
    def __init__(self):
        pass
"""
        temp_file = _create_temp_file(code)
        ast = parser.parse_file(temp_file, context)
        assert ast is not None

    def test_parse_imports(self):
        """Parse import statements."""
        code = """
import os
from typing import List
from . import local_module
"""
        temp_file = _create_temp_file(code)
        ast = parser.parse_file(temp_file, context)
        assert ast is not None

    def test_entities_have_source_id(self):
        """All entities with source_range get source_file_id set."""
        code = """
import os
from typing import List

class MyClass:
    def method(self) -> None:
        pass

def func():
    x = 1
"""
        temp_file = _create_temp_file(code)
        ctx = Context()
        source_file = parser.parse_file(temp_file, ctx)
        for entity in ctx.entity_registry.values():
            sr = getattr(entity, "source_range", None)
            if sr is not None:
                assert sr.source_id == source_file.id, (
                    f"{type(entity).__name__} missing source_id"
                )

    def test_source_id_on_control_flow_entities(self):
        """Control flow entities also get source_id set on their source_range."""
        code = """
if True:
    class X:
        pass
elif False:
    def y():
        pass
else:
    z = 1
"""
        temp_file = _create_temp_file(code)
        ctx = Context()
        source_file = parser.parse_file(temp_file, ctx)
        for entity in ctx.entity_registry.values():
            sr = getattr(entity, "source_range", None)
            if sr is not None:
                assert sr.source_id == source_file.id, (
                    f"{type(entity).__name__} missing source_id"
                )

    def test_parse_empty_code(self):
        """Handle empty code."""
        code = ""
        temp_file = _create_temp_file(code)
        ast = parser.parse_file(temp_file, context)
        assert ast is not None


class TestVariableExtraction:
    """Test variable declaration extraction with fqn and parent_id."""

    def _get_variable(self, code: str, index: int = 0):
        import tempfile as tf

        ctx = Context()
        with tf.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as tmp:
            tmp.write(code)
            tmp_path = tmp.name
        source_file = parser.parse_file(tmp_path, ctx)
        var_id = source_file.variable_ids[index]
        return ctx.entity_registry.get(var_id), source_file

    def test_simple_assignment_fqn(self):
        var_decl, source_file = self._get_variable("x = 1")
        assert isinstance(var_decl, VariableDeclaration)
        assert var_decl.parent_id == source_file.id
        assert isinstance(var_decl.variable_binding, SimpleBinding)
        assert var_decl.variable_binding.name == "x"
        assert var_decl.variable_binding.fqn.endswith(".x")

    def test_annotated_assignment_fqn(self):
        var_decl, source_file = self._get_variable("x: int = 1")
        assert isinstance(var_decl, VariableDeclaration)
        assert var_decl.parent_id == source_file.id
        assert isinstance(var_decl.variable_binding, SimpleBinding)
        assert var_decl.variable_binding.name == "x"
        assert var_decl.variable_binding.fqn.endswith(".x")
        assert var_decl.type_annotation is not None

    def test_constant_detection(self):
        var_decl, _ = self._get_variable("FOO = 'bar'")
        assert isinstance(var_decl, PythonConstant)
        assert isinstance(var_decl.variable_binding, SimpleBinding)
        assert var_decl.variable_binding.fqn.endswith(".FOO")

    def _get_variables(self, code: str, path: str | None = None):
        ctx = Context()
        if path is None:
            with tf.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as tmp:
                path = tmp.name
        with open(path, "w") as f:
            f.write(code)
        source_file = parser.parse_file(path, ctx)
        variables = [ctx.entity_registry.get(i) for i in source_file.variable_ids]
        return variables, source_file

    def test_tuple_unpacking_binds_each_name(self):
        variables, source_file = self._get_variables("a, b = 1, 2")
        assert [v.variable_binding.name for v in variables] == ["a", "b"]
        for var_decl in variables:
            assert type(var_decl) is VariableDeclaration
            assert var_decl.parent_id == source_file.id
            assert isinstance(var_decl.variable_binding, SimpleBinding)
            assert var_decl.variable_binding.fqn == (
                f"{source_file.fqn}.{var_decl.variable_binding.name}"
            )
        assert len({v.id for v in variables}) == 2

    def test_destructuring_source_range_is_the_bound_name(self):
        variables, _ = self._get_variables("a, rest = 1, 2")
        ranges = [
            (
                v.source_range.lineno,
                v.source_range.col_offset,
                v.source_range.end_col_offset,
            )
            for v in variables
        ]
        assert ranges == [(1, 0, 1), (1, 3, 7)]
        assert all(v.value_range is not None for v in variables)

    def test_destructuring_forms_bind_every_name(self):
        code = (
            "(c, d) = (3, 4)\n"
            "e, *rest = [5, 6, 7]\n"
            "[f, g] = [8, 9]\n"
            "(h, (i, j)) = 1, (2, 3)\n"
            "n, = [1]\n"
        )
        variables, _ = self._get_variables(code)
        names = [v.variable_binding.name for v in variables]
        assert names == ["c", "d", "e", "rest", "f", "g", "h", "i", "j", "n"]

    def test_destructuring_skips_attribute_and_subscript_targets(self):
        variables, _ = self._get_variables("o.attr, k = 1, 2\nx[0], m = 1, 2\n")
        assert [v.variable_binding.name for v in variables] == ["k", "m"]

    def test_destructuring_detects_constants_per_name(self):
        variables, _ = self._get_variables("LIMIT, count = 10, 0")
        assert [(type(v), v.variable_binding.name) for v in variables] == [
            (PythonConstant, "LIMIT"),
            (VariableDeclaration, "count"),
        ]

    def test_destructuring_ids_are_stable_across_parses(self):
        with tf.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as tmp:
            path = tmp.name
        first, _ = self._get_variables("a, b = 1, 2", path)
        second, _ = self._get_variables("a, b = 1, 2", path)
        assert len(first) == 2
        assert [v.id for v in first] == [v.id for v in second]


class TestControlFlowImports:
    """Test imports inside control flow blocks get proper FQN and source_id."""

    def _find_import_aliases(self, ctx, source_file):
        aliases = []
        for entity in ctx.entity_registry.values():
            from deproc.plugins.python.parser.models import PythonImportAlias

            if isinstance(entity, PythonImportAlias):
                aliases.append(entity)
        return aliases

    def test_imports_in_if_elif_else_get_fqn(self):
        """IMPORT_ALIAS inside if/elif/else blocks has proper FQN (not None)."""
        code = """
import sys

if sys.platform == "win32":
    from .impl import WinHandler
elif sys.platform == "darwin":
    from .impl import MacHandler
else:
    from .impl import LinuxHandler
"""
        import tempfile as tf

        ctx = Context()
        with tf.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as tmp:
            tmp.write(code)
            tmp_path = tmp.name
        parser.parse_file(tmp_path, ctx)

        for entity in ctx.entity_registry.values():
            from deproc.plugins.python.parser.models import PythonImportAlias

            if isinstance(entity, PythonImportAlias):
                assert entity.fqn is not None, (
                    f"IMPORT_ALIAS '{entity.name}' has fqn=None"
                )

    def test_import_aliases_in_if_branches_have_correct_fqn(self):
        """Each IMPORT_ALIAS in different if/elif/else branches gets its own correct FQN."""
        code = """
import sys

if sys.platform == "win32":
    from .platforms import Config
elif sys.platform == "darwin":
    from .platforms import Config
else:
    from .platforms import Config
"""
        import tempfile as tf

        ctx = Context()
        with tf.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as tmp:
            tmp.write(code)
            tmp_path = tmp.name
        parser.parse_file(tmp_path, ctx)

        config_aliases = [
            e
            for e in self._find_import_aliases(ctx, None)
            if getattr(e, "name", "") == "Config"
        ]
        assert len(config_aliases) >= 1, "Expected at least one Config alias"
        for alias in config_aliases:
            assert alias.fqn is not None
            assert alias.fqn.endswith(".Config")

    def test_aliased_import_in_control_flow(self):
        """IMPORT_ALIAS with 'as' alias inside a control flow block gets FQN."""
        code = """
import sys

if sys.platform == "win32":
    from .backends import WinHandler as Handler
else:
    from .backends import LinuxHandler as Handler
"""
        import tempfile as tf

        ctx = Context()
        with tf.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as tmp:
            tmp.write(code)
            tmp_path = tmp.name
        parser.parse_file(tmp_path, ctx)

        aliases = [
            e
            for e in ctx.entity_registry.values()
            if type(e).__name__ == "PythonImportAlias"
        ]
        for alias in aliases:
            if alias.name in ("WinHandler", "LinuxHandler"):
                assert alias.fqn is not None, f"alias {alias.name} fqn is None"
                assert alias.fqn.endswith(".Handler"), (
                    f"alias fqn {alias.fqn} should end with .Handler"
                )

    def test_source_id_on_imports_in_control_flow(self):
        """IMPORT_ALIAS and IMPORT_STATEMENT inside control flow blocks have source_id."""
        code = """
if True:
    import os
    from typing import List
elif False:
    from collections import defaultdict
else:
    from datetime import datetime
"""
        import tempfile as tf

        ctx = Context()
        with tf.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as tmp:
            tmp.write(code)
            tmp_path = tmp.name
        source_file = parser.parse_file(tmp_path, ctx)
        for entity in ctx.entity_registry.values():
            sr = getattr(entity, "source_range", None)
            if sr is not None:
                assert sr.source_id == source_file.id, (
                    f"{type(entity).__name__} missing source_id"
                )

    def test_import_statements_in_try_except_get_fqn(self):
        """IMPORT_ALIAS inside try/except/finally blocks has proper FQN."""
        code = """
import sys

try:
    from .stable import ModuleA
except ImportError:
    from .fallback import ModuleB
else:
    from .alt import ModuleC
finally:
    from .cleanup import ModuleD
"""
        import tempfile as tf

        ctx = Context()
        with tf.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as tmp:
            tmp.write(code)
            tmp_path = tmp.name
        parser.parse_file(tmp_path, ctx)

        for entity in ctx.entity_registry.values():
            from deproc.plugins.python.parser.models import PythonImportAlias

            if isinstance(entity, PythonImportAlias):
                assert entity.fqn is not None, (
                    f"IMPORT_ALIAS '{entity.name}' in try/except has fqn=None"
                )

    def test_nested_control_flow_imports(self):
        """Import inside nested control flow blocks (if inside if) get proper FQN."""
        code = """
import sys

if sys.platform == "linux":
    if sys.version_info >= (3, 11):
        from .impl import NewFeature
    else:
        from .impl import LegacyFeature
"""
        import tempfile as tf

        ctx = Context()
        with tf.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as tmp:
            tmp.write(code)
            tmp_path = tmp.name
        parser.parse_file(tmp_path, ctx)

        aliases = [
            e
            for e in ctx.entity_registry.values()
            if type(e).__name__ == "PythonImportAlias"
            and "Feature" in str(getattr(e, "name", ""))
        ]
        for alias in aliases:
            assert alias.fqn is not None, (
                f"nested IMPORT_ALIAS '{alias.name}' has fqn=None"
            )
            assert alias.fqn.endswith(f".{alias.name}"), (
                f"alias fqn {alias.fqn} should end with .{alias.name}"
            )


class TestAllExports:
    def test_all_exports_list(self):
        code = '__all__ = ["Foo", "Bar"]\n'
        ctx = Context()
        with tf.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as tmp:
            tmp.write(code)
            tmp_path = tmp.name
        sf = parser.parse_file(tmp_path, ctx)
        assert sf.all_exports == ["Foo", "Bar"]

    def test_all_exports_no_all(self):
        code = "x = 1\n"
        ctx = Context()
        with tf.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as tmp:
            tmp.write(code)
            tmp_path = tmp.name
        sf = parser.parse_file(tmp_path, ctx)
        assert sf.all_exports is None

    def test_all_exports_empty_list(self):
        code = "__all__ = []\n"
        ctx = Context()
        with tf.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as tmp:
            tmp.write(code)
            tmp_path = tmp.name
        sf = parser.parse_file(tmp_path, ctx)
        assert sf.all_exports == []

    def test_all_exports_tuple(self):
        code = '__all__ = ("Foo", "Bar")\n'
        ctx = Context()
        with tf.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as tmp:
            tmp.write(code)
            tmp_path = tmp.name
        sf = parser.parse_file(tmp_path, ctx)
        assert sf.all_exports == ["Foo", "Bar"]

    def test_all_exports_with_imports(self):
        code = (
            'from .submod import helper_func\n__all__ = ["helper_func", "SomeClass"]\n'
        )
        ctx = Context()
        with tf.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as tmp:
            tmp.write(code)
            tmp_path = tmp.name
        sf = parser.parse_file(tmp_path, ctx)
        assert sf.all_exports == ["helper_func", "SomeClass"]


class TestImportExtraction:
    def test_dotted_import_tracks_source_and_binding(self, tmp_path):
        path = tmp_path / "consumer.py"
        path.write_text("import package.module\nimport package.other as other\n")
        ctx = Context(base_path=str(tmp_path))
        source_file = parser.parse_file(str(path), ctx)

        statements = [
            ctx.entity_registry.get(import_id)
            for import_id in source_file.import_stmt_ids
        ]
        aliases = [
            ctx.entity_registry.get(alias_id)
            for statement in statements
            for alias_id in statement.name_ids
        ]

        assert [statement.path for statement in statements] == [
            "package.module",
            "package.other",
        ]
        assert [
            (alias.name, alias.alias, alias.fqn, alias.import_path) for alias in aliases
        ] == [
            ("package.module", None, "consumer.package", "package.module"),
            ("package.other", "other", "consumer.other", "package.other"),
        ]

    def test_relative_import_keeps_prefix(self, tmp_path):
        path = tmp_path / "consumer.py"
        path.write_text(
            "from .sibling import Item\nfrom .. import parent\nfrom . import *\n"
        )
        ctx = Context(base_path=str(tmp_path))
        source_file = parser.parse_file(str(path), ctx)

        statements = [
            ctx.entity_registry.get(import_id)
            for import_id in source_file.import_stmt_ids
        ]

        assert [statement.path for statement in statements] == [
            ".sibling",
            "..",
            ".",
        ]
        assert statements[-1].wildcard is True


def _write_bytes(content: bytes) -> str:
    with tf.NamedTemporaryFile(delete=False, mode="wb", suffix=".py") as tmp:
        tmp.write(content)
        return tmp.name


def _parse_bytes(content: bytes):
    ctx = Context()
    source_file = parser.parse_file(_write_bytes(content), ctx)
    classes = {
        e.name: e for e in ctx.entity_registry.values() if isinstance(e, PythonClass)
    }
    return source_file, classes


def _range_text(source: str, source_range) -> str:
    line = source.encode("utf-8").split(b"\n")[source_range.lineno - 1]
    return line[source_range.col_offset : source_range.end_col_offset].decode("utf-8")


class TestSourceEncoding:
    """Test decoding of source files that are not plain UTF-8."""

    CODE = (
        "# -*- coding: {encoding} -*-\n"
        "class Invoice:\n"
        '    """{doc}"""\n'
        "\n"
        "\n"
        "class Parcel:\n"
        "    pass\n"
    )

    def test_declared_encoding_is_used(self):
        text = self.CODE.format(encoding="big5", doc="發票")
        source_file, classes = _parse_bytes(text.encode("big5"))
        assert source_file.source == text
        assert set(classes) == {"Invoice", "Parcel"}
        docstring_range = classes["Invoice"].docstring_range
        assert _range_text(source_file.source, docstring_range) == '"""發票"""'

    def test_declared_single_byte_encoding_is_used(self):
        text = self.CODE.format(encoding="latin-1", doc="café")
        source_file, classes = _parse_bytes(text.encode("latin-1"))
        assert source_file.source == text
        assert set(classes) == {"Invoice", "Parcel"}

    def test_valid_utf8_is_read_as_before(self):
        text = self.CODE.format(encoding="latin-1", doc="café")
        source_file, _ = _parse_bytes(text.encode("utf-8"))
        assert source_file.source == text

    def test_utf8_bom_is_kept_as_before(self):
        text = self.CODE.format(encoding="utf-8", doc="café")
        source_file, classes = _parse_bytes(b"\xef\xbb\xbf" + text.encode("utf-8"))
        assert source_file.source == "\ufeff" + text
        assert set(classes) == {"Invoice", "Parcel"}

    def test_undecodable_source_is_parsed_with_replacement(self, caplog):
        for header in (b"# acme\n", b"# -*- coding: acme-unknown -*-\n"):
            content = header + b"# caf\xe9\nclass Invoice:\n    pass\n"
            with caplog.at_level("WARNING"):
                source_file, classes = _parse_bytes(content)
            assert "Invoice" in classes
            assert "\ufffd" in source_file.source
            assert "could not be decoded" in caplog.text
            caplog.clear()

    def test_declared_encoding_is_kept_when_one_byte_is_undecodable(self, caplog):
        content = (
            b"# -*- coding: cp1252 -*-\n"
            b"# caf\xe9 \x81\n"
            b'class Invoice:\n    """caf\xe9"""\n'
        )
        with caplog.at_level("WARNING"):
            source_file, classes = _parse_bytes(content)
        assert "Invoice" in classes
        assert source_file.source.count("café") == 2
        assert source_file.source.count("\ufffd") == 1
        assert "could not be decoded" in caplog.text

    def test_encoding_that_is_not_ascii_compatible_is_not_used(self, caplog):
        content = b'# coding: utf-16\nclass Invoice:\n    x = "\xe9"\n'
        with caplog.at_level("WARNING"):
            source_file, classes = _parse_bytes(content)
        assert "Invoice" in classes
        assert source_file.source.startswith("# coding: utf-16\n")
        assert "could not be decoded" in caplog.text

    def test_decoded_surrogates_do_not_raise(self, caplog):
        for encoding in ("unicode_escape", "raw_unicode_escape"):
            content = (
                f"# coding: {encoding}\n".encode()
                + b'class Invoice:\n    x = "\\ud800 caf\xe9"\n'
            )
            with caplog.at_level("WARNING"):
                source_file, classes = _parse_bytes(content)
            assert "Invoice" in classes
            source_file.source.encode("utf-8")
            assert "could not be decoded" in caplog.text
            caplog.clear()

    def test_declaration_naming_a_codec_that_is_not_a_text_encoding(self, caplog):
        for encoding in ("hex", "rot13", "base64", "zlib", "undefined", "idna"):
            content = (
                f"# coding: {encoding}\n".encode() + b'class Invoice:\n    x = "\xe9"\n'
            )
            with caplog.at_level("WARNING"):
                source_file, classes = _parse_bytes(content)
            assert "Invoice" in classes
            assert source_file.source.startswith(f"# coding: {encoding}\n")
            assert "could not be decoded" in caplog.text
            caplog.clear()

    def test_declaration_line_with_non_utf8_bytes(self):
        content = (
            b"# -*- coding: latin-1 -*- (c) Jos\xe9\n"
            b'class Invoice:\n    """caf\xe9"""\n'
        )
        source_file, classes = _parse_bytes(content)
        assert source_file.source == content.decode("latin-1")
        assert "Invoice" in classes

    def test_declaration_in_a_file_with_cr_line_endings(self):
        content = b'# coding: cp1252\rclass Invoice:\r    """caf\xe9"""\r'
        source_file, _ = _parse_bytes(content)
        assert source_file.source == content.decode("cp1252")

    def test_codecs_that_change_ascii_are_not_used(self, caplog):
        for encoding, body in (
            ("unicode_escape", b"x = '\\n\xe9'\n"),
            ("raw_unicode_escape", b"x = '\\u0041\xe9'\n"),
            ("utf-7", b"x = a + b  # \xe9\n"),
            ("hz", b"x = '~{'  # \xe9\n"),
        ):
            content = (
                f"# coding: {encoding}\n".encode() + b"class Invoice:\n    " + body
            )
            with caplog.at_level("WARNING"):
                source_file, classes = _parse_bytes(content)
            assert "Invoice" in classes
            assert source_file.source.count("\n") == content.count(b"\n")
            ascii_text = content.decode("ascii", errors="replace")
            assert source_file.source == ascii_text
            assert "could not be decoded" in caplog.text
            caplog.clear()

    @pytest.mark.parametrize(
        "error",
        [LookupError("'hex' is not a text encoding"), UnicodeError("undefined")],
    )
    def test_encoding_detection_errors_fall_back_to_utf8(
        self, monkeypatch, caplog, error
    ):
        def detect_encoding(readline):
            raise error

        monkeypatch.setattr(
            "deproc.plugins.python.parser.main.tokenize",
            SimpleNamespace(detect_encoding=detect_encoding),
        )
        content = b'# coding: hex\nclass Invoice:\n    x = "caf\xe9"\n'
        with caplog.at_level("WARNING"):
            source_file, classes = _parse_bytes(content)
        assert "Invoice" in classes
        assert source_file.source == content.decode("utf-8", errors="replace")
        assert "could not be decoded" in caplog.text

    @pytest.mark.parametrize(
        ("content", "text", "has_problems"),
        [
            ("caf\u00e9\n".encode(), "caf\u00e9\n", False),
            (
                "# -*- coding: big5 -*-\nx = '\u767c\u7968'\n".encode("big5"),
                "# -*- coding: big5 -*-\nx = '\u767c\u7968'\n",
                False,
            ),
            (b"x = '\xff'\n", "x = '\ufffd'\n", True),
        ],
    )
    def test_decode_source(self, content, text, has_problems):
        decoded, problems = decode_source(content)
        assert decoded == text
        assert bool(problems) is has_problems
