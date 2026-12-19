"""Reproducible timing and layout checks with an independent integer-time model."""

import io
import json
import os
import random
import runpy
from fractions import Fraction
from pathlib import Path

import pytest

from waveview import Diagram, WaveError
from waveview.cli import main as cli_main


@pytest.mark.parametrize(
    "path",
    sorted(Path(__file__).with_name("scenarios").glob("*.py")),
    ids=lambda path: path.stem,
)
def test_protocol_scenario(path):
    diagram = runpy.run_path(str(path))["d"]
    report = diagram.to_dict()
    assert report["ok"], (report["warnings"], report["layout_issues"])


@pytest.mark.parametrize("seed", range(int(os.getenv("WAVEVIEW_STRESS_CASES", "12"))))
def test_random_diagram(seed):
    rng = random.Random(seed)
    period = rng.choice([8, 12, 16, 20])
    high = period // 4 * rng.randint(1, 3)
    phase = rng.randrange(period)
    idle = rng.randrange(2)
    gated = rng.choice([True, False])
    windows = [
        (rng.randrange(12), rng.randrange(30, 50)),
        (rng.randrange(55, 72), rng.randrange(99, 120)),
    ]
    end = 120 + 2 * period
    windows.append((120, end))
    unit = rng.choice(["ps", "ns", "us", "ms"])
    diagram = Diagram(
        title=f"回归 <{seed}> & timing",
        timescale=unit,
        end=end,
        theme=rng.choice(["light", "dark", "bamboo"]),
        font=rng.choice(["default", "Iosevka", "JetBrains Mono"]),
        width=rng.choice([640, 900, 1169, 1170, 1800, 2400]),
    )
    clock = diagram.clock(
        "clk",
        period=period,
        phase=phase,
        duty=Fraction(high, period),
        idle=idle,
        gated=gated,
        tco=seed % period,
    )
    if gated:
        for start, stop in windows:
            clock.enable(start).disable(stop)
    valid = diagram.wire("valid", init=0)
    ready = diagram.wire("ready", init=1)
    q = diagram.wire("q", init=0)
    diagram.bus("state", init="IDLE")
    gaps = [
        (rng.randint(18, 25), rng.randint(30, 36)),
        (rng.randint(76, 80), rng.randint(84, 92)),
    ]

    def visible(time):
        return not any(start < time < stop for start, stop in gaps)

    changes = sorted(rng.sample([time for time in range(120) if visible(time)], 10))
    for time in sorted(set(changes) | {60} | {start for start, stop in gaps}):
        diagram.at(time)
        if time in changes:
            diagram.set(valid=1 - changes.index(time) % 2)
        if time == 60:
            diagram.set(state="运行 & DATA")
        for start, stop in gaps:
            if time == start:
                diagram.gap(stop - start)
    diagram.at(120)
    diagram.posedge(clock)(q=1)
    step = diagram.steps[-1]
    assert step.edge_clock is clock
    assert step.changes == [(q, 0, 1)]
    assert step.edge_time is not None
    assert step.time - step.edge_time == clock.tco
    if seed % period:
        assert step.time > step.edge_time

    diagram.marker(60, "启动")
    diagram.measure(40, 70, "延迟")
    diagram.region(ready, 40, 70, "响应窗口")
    diagram.arrow((valid, changes[0]), (ready, changes[-1]), "请求")
    diagram.note(valid, changes[rng.randrange(len(changes))], "跳变")
    diagram.caption("折叠两个空闲区间")

    def level(time):
        if gated and not any(start <= time < stop for start, stop in windows):
            return idle
        return int((time - phase) % period < high)

    for kind, target in [("rise", 1), ("fall", 0)]:
        edges = [
            time
            for time in range(end)
            if level(time - 1) != target and level(time) == target
        ]
        expected = [
            (index, time) for index, time in enumerate(edges, 1) if visible(time)
        ]
        rows = diagram.sample(clock, kind)
        assert [(row["edge"], row["time"]) for row in rows] == [
            (index, f"{time}{unit}") for index, time in expected
        ]
        assert [
            row["time"] for row in diagram.sample(clock, kind, include_gaps=True)
        ] == [f"{time}{unit}" for time in edges]
        for row, (_, time) in zip(rows, expected, strict=True):
            sample = row["signals"]["valid"]
            assert sample["sampled"] == str(
                sum(change < time for change in changes) % 2
            )
            assert sample["after"] == str(sum(change <= time for change in changes) % 2)
        beats = diagram.handshakes(clock, valid, ready, edge=kind)
        assert [beat["edge"] for beat in beats] == [
            index
            for index, time in expected
            if sum(change < time for change in changes) % 2
        ]

        assert (
            diagram.expect_handshake(clock, valid, ready, edge=kind, count=len(beats))
            == beats
        )

    assert diagram.expect_stable(ready, 0, 120) == 1
    with pytest.raises(WaveError, match="跳变"):
        diagram.expect_stable(valid, 0, 120)
    assert diagram.to_svg() == diagram.to_svg()
    report = diagram.to_dict()
    assert report["ok"], (report["warnings"], report["layout_issues"])


@pytest.mark.parametrize("use_event", [False, True], ids=["wait", "event"])
def test_gated_handshake_cannot_move_to_delayed_update(use_event):
    d = Diagram(end=30)
    clk = d.clock("clk", period=10, tco=2, gated=True)
    clk.enable(0)
    d.wire("valid", init=1)
    d.wire("ready", init=1)
    d.wire("q", init=0)
    wait = d.posedge(clk, 2)
    ref = wait(q=1) if use_event else wait
    assert d.expect_handshake(clk, "valid", "ready", at=ref)
    if use_event:
        assert d.sample(clk)[1]["signals"]["q"] == {
            "sampled": "0",
            "after": "1",
            "changed": True,
        }
    with pytest.raises(WaveError, match="触发沿类型不匹配"):
        d.expect_handshake(clk, "valid", "ready", at=ref, edge="fall")
    clk.disable(5).enable(12)
    assert d.expect_handshake(clk, "valid", "ready", at=12)
    with pytest.raises(WaveError, match="10ns.*触发沿已消失"):
        d.expect_handshake(clk, "valid", "ready", at=ref)


def test_initial_gap_filtered_summary(monkeypatch, capsys):
    script = """from waveview import Diagram
d = Diagram(end=60)
clk = d.clock("clk", period=10)
d.clock("other", period=12)
d.wire("valid", init=1)
d.wire("ready", init=1)
d.gap(20)
d.expect_handshake(clk, "valid", "ready", at=10, include_gaps=True)
"""
    monkeypatch.setattr("sys.stdin", io.StringIO(script))
    args = [
        "check",
        "-",
        "--clock",
        "clk",
        "--signals",
        "valid",
        "--summary",
        "--strict",
        "-f",
        "json",
    ]
    assert cli_main(args) == 0
    info = json.loads(capsys.readouterr().out)
    assert [row["name"] for row in info["clocks"]] == ["clk"]
    assert [row["name"] for row in info["signals"]] == ["valid"]
    assert "clock_samples" not in info and "steps" not in info
