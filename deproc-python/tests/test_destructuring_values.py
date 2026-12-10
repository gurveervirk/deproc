import random

import pytest
from deproc.core.context import Context
from deproc.core.interfaces.parser.models import (
    UnpackFromEnd,
    UnpackItem,
    UnpackRest,
)
from deproc.plugins.python.parser import PythonSourceParser


def _parse(tmp_path, source):
    path = tmp_path / "rates.py"
    path.write_text(source)
    ctx = Context()
    module = PythonSourceParser().parse_file(str(path), ctx)
    lines = source.splitlines(keepends=True)
    variables = {}
    for variable_id in module.variable_ids:
        variable = ctx.entity_registry.get(variable_id)
        variables[variable.variable_binding.name] = (
            _text(lines, variable.value_range),
            variable.value_path,
        )
    return variables


def _text(lines, source_range):
    if source_range is None:
        return None
    start = source_range.lineno - 1
    end = source_range.end_lineno - 1
    if start == end:
        return lines[start][source_range.col_offset : source_range.end_col_offset]
    parts = [lines[start][source_range.col_offset :]]
    parts += lines[start + 1 : end]
    parts.append(lines[end][: source_range.end_col_offset])
    return "".join(parts)


def _follow(value, path):
    for step in path:
        items = list(value)
        if isinstance(step, UnpackItem):
            value = items[step.index]
        elif isinstance(step, UnpackFromEnd):
            value = items[len(items) - step.index]
        else:
            value = items[step.start : len(items) - step.end]
    return value


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("low, high = 1, 2\n", {"low": ("1", []), "high": ("2", [])}),
        ("[low, high] = [1, 2]\n", {"low": ("1", []), "high": ("2", [])}),
        (
            "first, *rest, last = load_rates()\n",
            {
                "first": ("load_rates()", [UnpackItem(0)]),
                "rest": ("load_rates()", [UnpackRest(1, 1)]),
                "last": ("load_rates()", [UnpackFromEnd(1)]),
            },
        ),
        (
            "a, (b, c) = 1, pair()\n",
            {
                "a": ("1", []),
                "b": ("pair()", [UnpackItem(0)]),
                "c": ("pair()", [UnpackItem(1)]),
            },
        ),
        (
            "(a, (b, c)) = 1, (2, 3)\n",
            {"a": ("1", []), "b": ("2", []), "c": ("3", [])},
        ),
        (
            "a, *rest = 1, 2, 3\n",
            {"a": ("1", []), "rest": ("1, 2, 3", [UnpackRest(1, 0)])},
        ),
        (
            "a, b, *rest, y, z = 1, 2, 3, 4, 5, 6\n",
            {
                "a": ("1", []),
                "b": ("2", []),
                "rest": ("1, 2, 3, 4, 5, 6", [UnpackRest(2, 2)]),
                "y": ("5", []),
                "z": ("6", []),
            },
        ),
    ],
)
def test_each_name_records_its_own_value(tmp_path, source, expected):
    assert _parse(tmp_path, source) == expected


@pytest.mark.parametrize(
    "source",
    [
        "a, b = *xs, 1\n",
        "a, b = {'x': 1, 'y': 2}\n",
        "a, b = {1, 2}\n",
        "a, b = 'xy'\n",
        "a, b = 1, 2, 3\n",
    ],
)
def test_value_is_not_narrowed_when_the_element_is_unknown(tmp_path, source):
    value = source.split(" = ", 1)[1].rstrip("\n")
    assert _parse(tmp_path, source) == {
        "a": (value, [UnpackItem(0)]),
        "b": (value, [UnpackItem(1)]),
    }


def test_chained_assignment_records_the_assigned_value(tmp_path):
    variables = _parse(tmp_path, "x = y = 1\na, b = c, d = 1, 2\n")

    assert variables["x"] == ("1", [])
    assert variables["a"] == ("1", [])
    assert variables["b"] == ("2", [])


def test_plain_assignment_value_has_no_path(tmp_path):
    assert _parse(tmp_path, "limit = 10\n") == {"limit": ("10", [])}


def _random_case(rng, counter):
    def name():
        counter[0] += 1
        return f"v{counter[0]}"

    def pattern(depth):
        size = rng.randint(1, 4)
        star = rng.randrange(size) if rng.random() < 0.4 else None
        parts = []
        for i in range(size):
            if i == star:
                parts.append(("star", name()))
            elif depth < 3 and rng.random() < 0.3:
                parts.append(("nested", pattern(depth + 1)))
            else:
                parts.append(("name", name()))
        return parts

    def target(parts, top):
        inner = []
        for kind, value in parts:
            if kind == "name":
                inner.append(value)
            elif kind == "star":
                inner.append("*" + value)
            else:
                inner.append(target(value, False))
        body = ", ".join(inner) + ("," if len(inner) == 1 else "")
        if top and rng.random() < 0.5:
            return body
        return rng.choice(["({})", "[{}]"]).format(body)

    def value(parts):
        star = next((i for i, p in enumerate(parts) if p[0] == "star"), None)
        fixed = [p for p in parts if p[0] != "star"]
        split = star if star is not None else len(fixed)
        items = [element(p) for p in fixed[:split]]
        if star is not None:
            items += [str(rng.randint(100, 199)) for _ in range(rng.randint(0, 3))]
        items += [element(p) for p in fixed[split:]]
        body = ", ".join(items)
        single = "," if len(items) == 1 else ""
        choice = rng.random()
        if choice < 0.4:
            return f"({body}{single})"
        if choice < 0.65:
            return f"[{body}]"
        if choice < 0.85:
            return f"gen([{body}])"
        return f"it({body}{single})"

    def element(part):
        kind, inner = part
        return value(inner) if kind == "nested" else str(rng.randint(0, 99))

    parts = pattern(0)
    rhs = value(parts)
    if rng.random() < 0.3 and rhs.startswith("(") and rhs.count(",") > 0:
        rhs = rhs[1:-1]
    return f"{target(parts, True)} = {rhs}\n"


def _gen(items):
    return (item for item in items)


def _it(*items):
    return iter(items)


@pytest.mark.parametrize("seed", range(5))
def test_value_and_path_match_python_assignment(tmp_path, seed):
    rng = random.Random(seed)
    counter = [0]
    environment = {"gen": _gen, "it": _it}
    checked = 0
    for _ in range(80):
        source = _random_case(rng, counter)
        expected = {}
        exec(source, dict(environment), expected)
        for name, (text, path) in _parse(tmp_path, source).items():
            assigned = eval(f"({text})", dict(environment))
            assert _follow(assigned, path) == expected[name], (source, name)
            checked += 1
    assert checked > 200


@pytest.mark.parametrize(
    "source",
    [
        "a, *\\\nrest = 1, 2, 3\n",
        "a, \\\nb = 1, 2\n",
        "a, b = 1, \\\n2\n",
        "a, b, c = (1, \\\n2, 3)\n",
        "first, *rest, \\\nlast = load()\n",
    ],
)
def test_line_continuations_do_not_shift_names_or_values(tmp_path, source):
    environment = {"load": lambda: [1, 2, 3, 4]}
    expected = {}
    exec(source, dict(environment), expected)

    variables = _parse(tmp_path, source)

    assert set(variables) == set(expected)
    for name, (text, path) in variables.items():
        assigned = eval(f"({text})", dict(environment))
        assert _follow(assigned, path) == expected[name], name
