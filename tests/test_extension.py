"""Tests for extensions/waveview.ts Markdown fence scanning & sandboxed child execution."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from waveview import WaveError
from waveview.cli import _extract_blocks

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "extensions" / "waveview.ts"


def _find_node() -> str | None:
    node = shutil.which("node") or (
        "/opt/homebrew/bin/node" if Path("/opt/homebrew/bin/node").exists() else None
    )
    if not node:
        return None
    ver = subprocess.run([node, "-v"], capture_output=True, text=True, check=False)
    if ver.returncode != 0:
        return None
    parts = ver.stdout.strip().lstrip("v").split(".")
    major, minor = int(parts[0]), int(parts[1])
    if (major, minor) < (22, 6):
        return None
    return node


def _run_node(script: str, extra_env: dict[str, str] | None = None) -> dict:
    node = _find_node()
    if node is None:
        pytest.skip("Node >= 22.6 required to execute extensions/waveview.ts directly")
    env = os.environ.copy()
    env["WAVEVIEW_ROOT"] = str(ROOT)
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        [
            node,
            "--experimental-strip-types",
            "--no-warnings",
            "--input-type=module",
            "-e",
            script,
        ],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, (
        f"node failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
    )
    return json.loads(proc.stdout)


def test_waveview_ts_fences_and_parity():
    node_code = f"""
import * as ext from {json.dumps(EXT.as_uri())};

const calls = [];
process.env.WAVEVIEW_BIN = "/nonexistent/fake_bin";

// Test replaceWaveFences fence handling + disable switch using a fake local CLI via python script in PATH/WAVEVIEW_BIN:
const md = [
  "Intro text",
  "",
  "````markdown",
  "```python_wave",
  "from waveview import Diagram",
  "d = Diagram()",
  "```",
  "````",
  "",
  "- item",
  "  ~~~python_wave",
  "  from waveview import Diagram",
  "  d = Diagram(title='Indented Tilde')",
  "  clk = d.clock('clk', period='10ns')",
  "  req = d.wire('req', init=0)",
  "  d.posedge(clk)(req=1)",
  "  ~~~",
].join("\\n") + "\\n";

process.env.WAVEVIEW_DISABLE = "1";
const disabledOut = ext.replaceWaveFences(md);
delete process.env.WAVEVIEW_DISABLE;

// Use actual CLI via uv or .venv by clearing fake WAVEVIEW_BIN:
delete process.env.WAVEVIEW_BIN;
ext.clearWaveCache();
const enabledOut = ext.replaceWaveFences(md);
const dedented = ext.dedentWaveCode("  a = 1\\n    b = 2\\n");

console.log(JSON.stringify({{
  disabledSame: disabledOut === md,
  enabledOut,
  dedented,
}}));
"""
    res = _run_node(node_code)
    assert res["disabledSame"] is True
    assert res["dedented"] == "a = 1\n  b = 2\n"
    out = res["enabledOut"]
    # Outer 4-backtick block kept verbatim (nested fence NOT rendered):
    assert "````markdown\n```python_wave" in out
    # Indented tilde block rendered to SVG fence (not error/raw):
    assert "```svg\n<svg" in out

    # Parity check with cli._extract_blocks on the same Markdown:
    md_for_cli = (
        "Intro text\n\n"
        "````markdown\n```python_wave\nbad\n```\n````\n\n"
        "- item\n  ~~~python_wave\n  d = Diagram()\n  ~~~\n"
    )
    assert _extract_blocks(md_for_cli, "test.md") == [("test.md", "d = Diagram()\n")]


def test_unclosed_outer_fence_and_streaming_stay_literal():
    markdown = "````markdown\n```python_wave\nd = Diagram()\n```\n"
    result = _run_node(f"""
import register, * as ext from {json.dumps(EXT.as_uri())};
const markdown = {json.dumps(markdown)};
let render;
register({{ registerAssistantTextRenderer: callback => {{ render = callback; }} }});
const streaming = render({{ text: markdown.slice(13), streaming: true }});
console.log(JSON.stringify({{ literal: ext.replaceWaveFences(markdown) === markdown, skipped: streaming === undefined }}));
""")
    assert result == {"literal": True, "skipped": True}
    with pytest.raises(WaveError, match="没有找到"):
        _extract_blocks(markdown, "unfinished.md")


def test_waveview_ts_cache_tracks_font_and_command_changes():
    result = _run_node(f"""
import * as ext from {json.dumps(EXT.as_uri())};
const code = "from waveview import Diagram\\nd = Diagram(title='cache')";
process.env.WAVEVIEW_FONT = "Iosevka";
const first = ext.renderWaveBlock(code);
process.env.WAVEVIEW_FONT = "JetBrains Mono";
const second = ext.renderWaveBlock(code);
process.env.WAVEVIEW_BIN = "/nonexistent/waveview";
const missing = ext.renderWaveBlock(code);
console.log(JSON.stringify({{ first, second, missing }}));
""")
    assert result["first"].startswith("```svg")
    assert result["first"] != result["second"]
    assert "'JetBrains Mono'" in result["second"]
    assert "未找到可执行文件" in result["missing"]


def test_waveview_ts_error_recovery_timeout_and_isolation(tmp_path: Path):
    fake_secret = "SUPER_SECRET_TOKEN_XYZ"
    node_code = f"""
import * as ext from {json.dumps(EXT.as_uri())};

// 1. Missing executable reports clean error and recovers immediately when WAVEVIEW_BIN is corrected (no permanent failure lock).
ext.clearWaveCache();
process.env.WAVEVIEW_BIN = "/nonexistent/no_such_waveview_cli";
const missingOut = ext.renderWaveBlock("from waveview import Diagram\\nd = Diagram()\\n");
delete process.env.WAVEVIEW_BIN;
const recoveredOut = ext.renderWaveBlock("from waveview import Diagram\\nd = Diagram(title='Recovered')\\nc = d.clock('c', period='10ns')\\nw = d.wire('w', init=0)\\nd.posedge(c)(w=1)\\n");

// 2. Timeout produces human-readable timeout message instead of "exit null".
ext.clearWaveCache();
process.env.WAVEVIEW_TIMEOUT_MS = "100";
const timeoutOut = ext.renderWaveBlock("while True:\\n    pass\\n");
delete process.env.WAVEVIEW_TIMEOUT_MS;

// 3. Child runs in tmpdir and strips secret env vars (prints them into ValueError message via stderr).
ext.clearWaveCache();
process.env.OPENAI_API_KEY = {json.dumps(fake_secret)};
const probeCode = [
  "import os",
  "raise ValueError('PROBE:' + os.getcwd() + '|SECRET=' + repr(os.environ.get('OPENAI_API_KEY')))",
].join("\\n");
const probeOut = ext.renderWaveBlock(probeCode);

console.log(JSON.stringify({{
  missingOut,
  recoveredOut,
  timeoutOut,
  probeOut,
}}));
"""
    res = _run_node(node_code)
    assert "未找到可执行文件" in res["missingOut"]
    assert res["recoveredOut"].startswith("```svg\n<svg")
    assert "执行超时" in res["timeoutOut"]
    assert "exit null" not in res["timeoutOut"]
    assert fake_secret not in res["probeOut"]
    assert "SECRET=None" in res["probeOut"]
    expected_tmp = os.path.realpath(tempfile.gettempdir())
    # Child cwd inside tmpdir should match resolved temp dir prefix:
    assert (
        f"PROBE:{expected_tmp}" in res["probeOut"]
        or f"PROBE:{tempfile.gettempdir().rstrip('/')}" in res["probeOut"]
    )


def test_waveview_ts_inherits_kitty_font_conf(tmp_path: Path):
    kitty_conf = tmp_path / "kitty.conf"
    kitty_conf.write_text(
        "font_family Iosevka\nsymbol_map U+4E00-U+9FFF LXGW WenKai Mono\n",
        encoding="utf-8",
    )
    node_code = f"""
import * as ext from {json.dumps(EXT.as_uri())};

ext.clearWaveCache();
process.env.WAVEVIEW_KITTY_CONF = {json.dumps(str(kitty_conf))};
const out = ext.renderWaveBlock([
  "from waveview import Diagram",
  "d = Diagram(title='Kitty Font')",
  "c = d.clock('clk', period='10ns')",
  "w = d.wire('w', init=0)",
  "d.posedge(c)(w=1)",
].join("\\n"));
console.log(JSON.stringify({{ out }}));
"""
    res = _run_node(node_code)
    out = res["out"]
    assert out.startswith("```svg\n<svg")
    assert "'Iosevka', 'LXGW WenKai Mono', " in out


def test_waveview_ts_timeout_bounds_spawn_exception_and_directory_caches():
    result = _run_node(f"""
import childProcess from "node:child_process";
import {{ syncBuiltinESMExports }} from "node:module";
import * as ext from {json.dumps(EXT.as_uri())};
process.env.WAVEVIEW_BIN = "/mock/waveview";
const timeouts = [];
childProcess.spawnSync = (_, args, options) => {{
  timeouts.push(options.timeout);
  if (options.input === "fail") throw new RangeError("spawn failed " + timeouts.length);
  return {{ status: 0, stdout: "<svg>" + timeouts.length + "</svg>" }};
}};
syncBuiltinESMExports();
process.env.WAVEVIEW_TIMEOUT_MS = "2147483647";
ext.renderWaveBlock("limit");
process.env.WAVEVIEW_TIMEOUT_MS = "2147483648";
const outputs = [];
function render() {{
  const pair = [ext.renderWaveBlock("ok"), ext.renderWaveBlock("fail")];
  outputs.push(pair);
  ext.renderWaveBlock("ok");
  ext.renderWaveBlock("fail");
}}
render();
for (const key of ["KITTY_CONFIG_DIRECTORY", "XDG_CONFIG_HOME", "HOME", "USERPROFILE"]) {{
  process.env[key] = "/changed/" + key;
  render();
}}
console.log(JSON.stringify({{ timeouts, outputs }}));
""")
    assert result["timeouts"] == [2_147_483_647] + [8000] * 10
    for idx, (success, failure) in enumerate(result["outputs"], 1):
        assert f"<svg>{2 * idx}</svg>" in success
        assert f"渲染失败：spawn failed {2 * idx + 1}" in failure
        assert "```python\nfail" in failure
