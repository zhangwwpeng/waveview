"""Run the documented Python examples and compare reference signatures with the API."""

import ast
import inspect
import json
import re
from pathlib import Path

import pytest

from waveview import Diagram
from waveview.cli import _scan_top_level_fences

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = "skills/waveview/references/api-and-schema.md"
DOCUMENTS = ["README.md", "docs/guide.md", "skills/waveview/SKILL.md", REFERENCE]


def blocks(language):
    for path in DOCUMENTS:
        content = (ROOT / path).read_text(encoding="utf-8")
        for index, (_, tag, body) in enumerate(_scan_top_level_fences(content)):
            if tag == language:
                yield pytest.param(path, body, id=f"{path}-{index}")


@pytest.mark.parametrize("path,body", list(blocks("python")))
def test_python_example(path, body, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    standalone = "from waveview import Diagram" in body
    namespace = {} if standalone else {"d": Diagram()}
    exec(compile(body, path, "exec"), namespace)
    report = namespace["d"].to_dict()
    assert report["svg_valid"] and not report["layout_issues"]
    if standalone:
        assert report["ok"], report["warnings"]


@pytest.mark.parametrize(
    "path,name",
    [(REFERENCE, "Diagram"), ("docs/guide.md", "Diagram"), ("docs/guide.md", "clock")],
)
def test_documented_signature(path, name):
    content = (ROOT / path).read_text(encoding="utf-8")
    (body,) = [
        body
        for _, tag, body in _scan_top_level_fences(content)
        if tag == "text" and body.startswith(name + "(")
    ]
    declaration = ast.parse(f"def {body.strip()}: pass").body[0]
    target = Diagram if declaration.name == "Diagram" else Diagram.clock
    actual = dict(inspect.signature(target).parameters)
    actual.pop("self", None)
    args = declaration.args
    names = [item.arg for item in args.args]
    assert names == list(actual)
    assert [ast.unparse(item.annotation) for item in args.args] == [
        item.annotation for item in actual.values()
    ]
    expected = [inspect.Parameter.empty] * (len(names) - len(args.defaults))
    expected.extend(ast.literal_eval(value) for value in args.defaults)
    assert expected == [item.default for item in actual.values()]


def test_reference_methods_and_report_schema():
    reference = (ROOT / REFERENCE).read_text(encoding="utf-8")
    methods = set(re.findall(r"`d\.(\w+)\(", reference))
    assert methods and all(
        callable(getattr(Diagram, method, None)) for method in methods
    )
    schema = json.loads(
        reference.split("### `waveview check --format json`")[1]
        .split("```json")[1]
        .split("```")[0]
    )
    diagram = Diagram(end=20)
    diagram.clock("clk", period=10)
    diagram.wire("valid", init=0)
    diagram.set(valid=1)
    actual = diagram.to_dict()
    assert actual.keys() == schema.keys()
    assert actual["canvas"].keys() == schema["canvas"].keys()
    for name in ["clocks", "signals", "steps"]:
        assert actual[name][0].keys() == schema[name][0].keys()
