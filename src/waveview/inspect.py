"""Structured timing inspection and layout self-check for AI & scripts."""

from __future__ import annotations

import json
import warnings
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from fractions import Fraction
from html import unescape
from typing import TYPE_CHECKING, Any, Literal

from .diagram import Event, Wait
from .errors import WaveError, WaveWarning
from .layout import AXIS_H, TimeMap, _merge_gaps, text_width
from .model import (
    Arrow,
    Clock,
    EdgeKind,
    Gap,
    Marker,
    Measure,
    Note,
    Region,
    Signal,
    Value,
)
from .svg import render_with_stats
from .units import format_freq, format_time

if TYPE_CHECKING:
    from .diagram import Diagram, TimeRef


def _format_width_driver(drv: dict[str, Any]) -> str:
    kind = drv["kind"]
    min_w = drv.get("min_width", 0)
    if kind == "bus":
        return f'{drv["signal"]}="{drv["value"]}" (需 ≥{min_w:g}px)'
    if kind == "clock_floor":
        return f"时钟最小周期宽度 (需 ≥{min_w:g}px)"
    if kind == "label_rail":
        return f"左侧标签栏与边距 (需 ≥{min_w:g}px)"
    if kind == "axis":
        return f"时间轴刻度与单位 (需 ≥{min_w:g}px)"
    if kind == "caption":
        return f"图注过长 (需 ≥{min_w:g}px)"
    if kind == "title":
        return f"标题过长 (需 ≥{min_w:g}px)"
    if kind == "note":
        return f'注释过长 {drv["row"]}="{drv["value"]}" (需 ≥{min_w:g}px)'
    if kind == "badge":
        return f"徽章过宽 (需 ≥{min_w:g}px)"
    if kind == "marker":
        return f'标记过长 "{drv["value"]}" (需 ≥{min_w:g}px)'
    return f"{kind} (需 ≥{min_w:g}px)"


def _edge_index(clk: Clock, kind: EdgeKind, t: Fraction) -> int:
    if not clk._gated:
        base = clk._base(kind)
        k = int((t - base) / clk.period)
        return k - clk._first_k(kind) + 1
    return clk._count_gated_edges(kind, t)


def _edge_updates(d: Diagram, clock: Clock) -> dict[Fraction, dict[Signal, Value]]:
    updates: dict[Fraction, dict[Signal, Value]] = {}
    for step in sorted(d.steps, key=lambda step: step.time):
        if step.edge_clock is clock and step.edge_time is not None:
            values = updates.setdefault(step.edge_time, {})
            for signal, _, value in step.changes:
                values[signal] = value
    return updates


def _sample_times(
    d: Diagram, clock: Clock, edge: EdgeKind, include_gaps: bool
) -> Iterator[Fraction]:
    if edge not in ("rise", "fall"):
        raise WaveError(f'edge 只能是 "rise" 或 "fall"，收到的是 {edge!r}')
    end = d.end
    gaps = [] if include_gaps else _merge_gaps(d.gaps, end)
    for start, stop in TimeMap(0.0, 1.0, gaps, end).visible():
        if clock._edge_kind_at(start) == edge:
            yield start
        for time, kind in clock.edges_between(start, stop):
            if kind == edge and time < end:
                yield time


def sample_clock(
    d: Diagram,
    clk: Clock | str,
    edge: EdgeKind = "rise",
    *,
    include_gaps: bool = False,
    signals: list[Signal] | None = None,
) -> list[dict[str, Any]]:
    """Sample all signals at every active ``edge`` of ``clk`` within ``[0, d.end)``.

    For each edge timestamp ``t``:
    - ``sampled`` is the signal value strictly before ``t`` (what a flip-flop captures).
    - ``after`` is the signal value at ``t`` (after synchronous updates at ``t``).
    """
    clock = d._clock(clk)
    updates = _edge_updates(d, clock)
    if signals is None:
        signals = [r for r in d.rows if isinstance(r, Signal)]

    samples: list[dict[str, Any]] = []
    for time in _sample_times(d, clock, edge, include_gaps):
        current = updates.get(time, {})
        sig_map: dict[str, dict[str, Any]] = {}
        for sig in signals:
            before = sig.value_before(time)
            after = current[sig] if sig in current else sig.value_at(time)
            sig_map[sig.name] = {
                "sampled": sig.display(before),
                "after": sig.display(after),
                "changed": type(before) is not type(after) or before != after,
            }
        samples.append(
            {
                "edge": _edge_index(clock, edge, time),
                "time": format_time(time, d.timescale),
                "time_s": float(time),
                "signals": sig_map,
            }
        )
    return samples


def find_handshakes(
    d: Diagram,
    clk: Clock | str,
    valid: Signal | str,
    ready: Signal | str,
    *,
    edge: EdgeKind = "rise",
    active: Value = 1,
    include_gaps: bool = False,
) -> list[dict[str, Any]]:
    """Return clock edges where both ``valid`` and ``ready`` sample equal to ``active``."""
    clock = d._clock(clk)
    v_sig = d._signal_ref(valid)
    r_sig = d._signal_ref(ready)
    v_target = d._normalise(v_sig, active)
    r_target = d._normalise(r_sig, active)
    return [
        {
            "edge": _edge_index(clock, edge, time),
            "time": format_time(time, d.timescale),
            "time_s": float(time),
        }
        for time in _sample_times(d, clock, edge, include_gaps)
        if v_sig.value_before(time) == v_target and r_sig.value_before(time) == r_target
    ]


def expect_handshake(
    d: Diagram,
    clk: Clock | str,
    valid: Signal | str,
    ready: Signal | str,
    *,
    at: TimeRef | None = None,
    count: int | None = None,
    edge: EdgeKind = "rise",
    active: Value = 1,
    include_gaps: bool = False,
) -> list[dict[str, Any]]:
    """Assert valid/ready handshake at ``at`` and/or exact ``count``, raising ``WaveError`` on mismatch."""
    clock = d._clock(clk)
    v_sig = d._signal_ref(valid)
    r_sig = d._signal_ref(ready)
    if edge not in ("rise", "fall"):
        raise WaveError(f'edge 只能是 "rise" 或 "fall"，收到的是 {edge!r}')
    v_val = d._normalise(v_sig, active)
    r_val = d._normalise(r_sig, active)
    if count is not None and (
        isinstance(count, bool) or not isinstance(count, int) or count < 0
    ):
        raise WaveError(f"count 必须是非负整数，收到的是 {count!r}")

    actual = find_handshakes(
        d, clock, v_sig, r_sig, edge=edge, active=active, include_gaps=include_gaps
    )

    if at is not None:
        if (
            isinstance(at, (Event, Wait))
            and at._edge_clock is clock
            and at._edge_time is not None
        ):
            edge_t = at._edge_time
            kind = clock._edge_kind_at(edge_t)
            if kind is None:
                raise WaveError(
                    f'时钟 "{clock.name}" 在 {format_time(edge_t, d.timescale)} 的触发沿已消失，请检查门控窗口'
                )
            if kind != edge:
                raise WaveError(
                    f'时钟 "{clock.name}" 在 {format_time(edge_t, d.timescale)} 的触发沿类型不匹配，期望 {edge}，实际 {kind}'
                )
        else:
            raw_t = d._resolve(at)
            if raw_t < 0:
                raise WaveError(
                    f"expect_handshake 的 at 时间不能是负数，收到的是 {at!r}"
                )
            if clock._edge_kind_at(raw_t) == edge:
                edge_t = raw_t
            elif (
                clock.tco > 0
                and raw_t - clock.tco >= 0
                and clock._edge_kind_at(raw_t - clock.tco) == edge
            ):
                edge_t = raw_t - clock.tco
            else:
                label = "上升" if edge == "rise" else "下降"
                raise WaveError(
                    f'{format_time(raw_t, d.timescale)} 不是时钟 "{clock.name}" 的有效{label}沿'
                )

        end = d.end
        if edge_t >= end:
            raise WaveError(
                f"握手边沿 {format_time(edge_t, d.timescale)} 超出采样范围 [0, {format_time(end, d.timescale)})"
            )
        if not include_gaps:
            visible = TimeMap(0.0, 1.0, _merge_gaps(d.gaps, end), end).visible()
            if not any(a <= edge_t <= b for a, b in visible):
                raise WaveError(
                    f"{format_time(edge_t, d.timescale)} 位于 gap 省略区间内（如确实要断言该拍，请传 include_gaps=True）"
                )

        v_before = v_sig.value_before(edge_t)
        r_before = r_sig.value_before(edge_t)
        v_ok = type(v_before) is type(v_val) and v_before == v_val
        r_ok = type(r_before) is type(r_val) and r_before == r_val
        if not (v_ok and r_ok):
            idx = _edge_index(clock, edge, edge_t)
            sym = "↑" if edge == "rise" else "↓"
            t_str = format_time(edge_t, d.timescale)
            current = _edge_updates(d, clock).get(edge_t, {})
            v_after = current.get(v_sig, v_sig.value_at(edge_t))
            r_after = current.get(r_sig, r_sig.value_at(edge_t))
            hints: list[str] = []
            if not v_ok and type(v_after) is type(v_val) and v_after == v_val:
                hints.append(
                    f'"{v_sig.name}" 在该沿才刚变为 {v_sig.display(v_after)}，要到下一拍才会被采样'
                )
            if not r_ok and type(r_after) is type(r_val) and r_after == r_val:
                hints.append(
                    f'"{r_sig.name}" 在该沿才刚变为 {r_sig.display(r_after)}，要到下一拍才会被采样'
                )
            hint_part = f"（{'；'.join(hints)}）" if hints else ""
            if actual:
                beats = ", ".join(f"#{h['edge']}({h['time']})" for h in actual)
                actual_part = f"实际发生握手的边沿：{beats}"
            else:
                actual_part = (
                    f'整张图中 "{v_sig.name}" 与 "{r_sig.name}" 从未同拍完成握手'
                )
            raise WaveError(
                f"在 {clock.name}{sym}#{idx} ({t_str}) 未发生握手："
                f"采样到 {v_sig.name}={v_sig.display(v_before)}, {r_sig.name}={r_sig.display(r_before)}"
                f"{hint_part}；{actual_part}"
            )

    if count is not None:
        if len(actual) != count:
            beats = (
                ", ".join(f"#{h['edge']}({h['time']})" for h in actual)
                if actual
                else "无"
            )
            raise WaveError(
                f'期望 "{v_sig.name}"/"{r_sig.name}" 在 {clock.name} 上发生 {count} 次握手，'
                f"实际发生 {len(actual)} 次（{beats}）"
            )
    elif at is None and not actual:
        raise WaveError(
            f'整张图中 "{v_sig.name}" 与 "{r_sig.name}" 从未在 {clock.name} 边沿发生握手'
        )

    return actual


def expect_stable(
    d: Diagram,
    sig: Signal | str,
    start: TimeRef,
    end: TimeRef,
    *,
    no_x: bool = True,
) -> Value:
    """Assert ``sig`` stays constant (and non-x/z when ``no_x=True``) throughout ``[start, end)``."""
    s = d._signal_ref(sig)
    t0 = d._resolve(start)
    t1 = d._resolve(end)
    if t0 < 0:
        raise WaveError(f"expect_stable 的开始时间不能是负数，收到的是 {start!r}")
    if t1 <= t0:
        raise WaveError("expect_stable 的结束时间必须晚于开始时间")

    ts = d.timescale
    initial = s.value_at(t0)
    if no_x and initial in ("x", "z"):
        raise WaveError(
            f'信号 "{s.name}" 在稳定窗口起点 {format_time(t0, ts)} 为 "{initial}"（要求非 x/z）'
        )

    for c in s.changes:
        if t0 < c.time < t1:
            if no_x and c.value in ("x", "z"):
                raise WaveError(
                    f'信号 "{s.name}" 在稳定窗口 [{format_time(t0, ts)}, {format_time(t1, ts)}) 内'
                    f'于 {format_time(c.time, ts)} 变为 "{c.value}"（要求非 x/z）'
                )
            if type(c.value) is not type(initial) or c.value != initial:
                raise WaveError(
                    f'信号 "{s.name}" 在稳定窗口 [{format_time(t0, ts)}, {format_time(t1, ts)}) 内发生了跳变：'
                    f"{format_time(c.time, ts)} 处 {s.display(initial)}→{s.display(c.value)}"
                )

    return initial


def _check_svg_text(
    root: ET.Element, diagram: Diagram, axis_y: float
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Check the final SVG coordinates independently of the placement algorithm."""
    width = float(root.attrib["width"])
    height = float(root.attrib["height"])
    metrics = diagram._fonts.metrics
    mono_family = unescape(diagram._fonts.mono)
    clipped = []
    ticks = []
    for element in root.iter("{http://www.w3.org/2000/svg}text"):
        label = element.text
        if not label:
            continue
        size = float(element.attrib["font-size"])
        baseline = float(element.attrib["y"])
        mono = element.get("font-family") == mono_family
        span = text_width(label, size, mono=mono, metrics=metrics)
        anchor = element.get("text-anchor", "start")
        left = (
            float(element.attrib["x"])
            - {"start": 0, "middle": 0.5, "end": 1}[anchor] * span
        )
        right = left + span
        overflow = {
            "left": -left,
            "right": right - width,
            "top": size * 0.8 - baseline,
            "bottom": baseline + size * 0.25 - height,
        }
        outside = {
            side: round(distance, 2)
            for side, distance in overflow.items()
            if distance > 0.02
        }
        if outside:
            clipped.append(
                {
                    "label": label,
                    "x": float(element.attrib["x"]),
                    "y": baseline,
                    "overflow_px": outside,
                }
            )
        if axis_y <= baseline < axis_y + AXIS_H:
            ticks.append((left, right, label))

    crowded = []
    previous_right = -float("inf")
    previous_label = ""
    for left, right, label in sorted(ticks):
        gap = round(left - previous_right, 2)
        if gap < 3.98:
            crowded.append({"first": previous_label, "second": label, "gap_px": gap})
        if right > previous_right:
            previous_right, previous_label = right, label
    return crowded, clipped


def _signal_summary(signal: Signal, end: Fraction, gaps: list[Gap]) -> dict[str, Any]:
    previous = signal.init
    transitions = hidden = outside = 0
    gap_index = 0
    for change in signal.changes:
        if change.time >= end:
            outside += 1
            continue
        if change.value == previous:
            continue
        previous = change.value
        transitions += 1
        while gap_index < len(gaps) and gaps[gap_index].end <= change.time:
            gap_index += 1
        if gap_index < len(gaps) and gaps[gap_index].start < change.time:
            hidden += 1
    return {
        "name": signal.name,
        "kind": signal.kind,
        "init": signal.display(signal.init),
        "final": signal.display(previous),
        "transitions": transitions,
        "hidden_transitions": hidden,
        "outside_assignments": outside,
    }


def to_dict(
    d: Diagram,
    extra_warnings: list[str] | None = None,
    *,
    summary: bool = False,
    clock_names: list[str] | None = None,
    signal_names: list[str] | None = None,
) -> dict[str, Any]:
    """Return full timing semantics, rendered SVG metrics, warnings, and layout diagnostics."""
    ts = d.timescale
    clocks = [row for row in d.rows if isinstance(row, Clock)]
    signals = [row for row in d.rows if isinstance(row, Signal)]
    if clock_names is not None:
        clocks = list(dict.fromkeys(d._clock(name) for name in clock_names))
    if signal_names is not None:
        names = [name.strip() for group in signal_names for name in group.split(",")]
        if not all(names):
            raise WaveError("--signals 需要非空信号名，例如 --signals valid,ready")
        signals = [d._signal(name) for name in dict.fromkeys(names)]
    focused = summary or clock_names is not None or signal_names is not None
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", WaveWarning)
        d.check()
    all_warnings = list(extra_warnings or []) + [str(w.message) for w in caught]

    svg, stats = render_with_stats(d)
    svg_valid = True
    svg_error: str | None = None
    crowded_ticks = []
    clipped_text = []
    try:
        root = ET.fromstring(svg)
    except ET.ParseError as exc:
        svg_valid = False
        svg_error = str(exc)
    else:
        crowded_ticks, clipped_text = _check_svg_text(root, d, stats.axis_y)

    layout_issues: list[str] = []
    for item in crowded_ticks:
        layout_issues.append(
            f'刻度拥挤："{item["first"]}" 与 "{item["second"]}" 间距 {item["gap_px"]:g}px，需至少 4px'
        )
    directions = {"left": "左", "right": "右", "top": "上", "bottom": "下"}
    for item in clipped_text:
        detail = "、".join(
            f"{directions[side]}侧 {amount:g}px"
            for side, amount in item["overflow_px"].items()
        )
        layout_issues.append(f'文字越界："{item["label"]}" 超出画布{detail}')
    for item in stats.truncated_labels:
        layout_issues.append(
            f'总线截断：{item["signal"]}@{item["start"]}~{item["end"]} 值 "{item["value"]}" 被截断为 "{item["shown"]}"'
        )
    for item in stats.dropped_labels:
        if item.get("reason") == "inside_gap":
            layout_issues.append(
                f'总线丢字：{item["signal"]}@{item["start"]}~{item["end"]} 值 "{item["value"]}" 完全落在 gap 省略区间内未能显示'
            )
        else:
            layout_issues.append(
                f'总线丢字：{item["signal"]}@{item["start"]}~{item["end"]} 值 "{item["value"]}" 因分段过窄未能显示'
            )
    for item in stats.crowded_arrows:
        layout_issues.append(
            f'箭头拥挤：{item["src"]} → {item["dst"]} "{item["label"]}" 与其他文字存在 {item["overlaps"]} 处重叠'
        )
    for item in stats.crowded_notes:
        layout_issues.append(
            f'注释拥挤：{item["target"]} "{item["label"]}" 与其他文字存在 {item["overlaps"]} 处重叠'
        )
    for item in stats.crowded_regions:
        layout_issues.append(
            f'区域拥挤：{item["row"]}@{item["start"]}~{item["end"]} "{item["label"]}" 与其他文字存在 {item["overlaps"]} 处重叠'
        )
    if stats.hit_width_cap and (stats.truncated_labels or stats.dropped_labels):
        cap_px = (
            int(d.max_width)
            if d.max_width and d.max_width == int(d.max_width)
            else d.max_width
        )
        bus_drv = next(
            (drv for drv in stats.width_drivers if drv["kind"] == "bus"), None
        )
        driver_hint = (
            f'（主要由 {bus_drv["signal"]}="{bus_drv["value"]}" 触发，至少需 {bus_drv["min_width"]:g}px）'
            if bus_drv
            else ""
        )
        layout_issues.append(
            f"画布已达 {cap_px}px 自动宽度上限{driver_hint}；可传 Diagram(max_width=None) 放开自适应宽度、"
            "传 d.bus(..., pad=False) 省略前导零，或用 d.gap(...) 折叠长空闲"
        )

    end = d.end
    gaps_merged = _merge_gaps(d.gaps, end)

    clock_data = [
        {
            "name": c.name,
            "label": c.label,
            "freq": format_freq(c.freq),
            "period": format_time(c.period, ts),
            "phase": format_time(c.phase, ts),
            "duty": float(c.duty),
            "tco": format_time(c.tco, ts),
            "gated": c._gated,
            "idle": c.idle if c._gated else None,
            "windows": [
                [format_time(ws, ts), format_time(we, ts) if we is not None else None]
                for ws, we in c.windows
            ],
            "groups": list(c.groups),
        }
        for c in clocks
    ]

    ok = svg_valid and not all_warnings and not layout_issues
    findings = {
        "WV001": not svg_valid,
        "WV002": all_warnings,
        "WV101": stats.truncated_labels,
        "WV102": stats.dropped_labels,
        "WV103": stats.crowded_arrows,
        "WV104": stats.crowded_notes,
        "WV105": stats.crowded_regions,
        "WV106": crowded_ticks,
        "WV107": clipped_text,
    }

    report: dict[str, Any] = {
        "ok": ok,
        "diagnostic_codes": [code for code, present in findings.items() if present],
        "svg_valid": svg_valid,
        "svg_error": svg_error,
        "title": d.title,
        "timescale": ts,
        "theme": d.theme,
        "font": {"families": list(d._fonts.families), "source": d._fonts.source},
        "end": format_time(end, ts),
        "canvas": {
            "width": stats.width,
            "height": stats.height,
            "px_per_ns": round(stats.px_per_ns, 4),
            "target_width": stats.target_width,
            "hit_width_cap": stats.hit_width_cap,
            "width_drivers": stats.width_drivers,
            "truncated_labels": stats.truncated_labels,
            "dropped_labels": stats.dropped_labels,
            "crowded_arrows": stats.crowded_arrows,
            "crowded_notes": stats.crowded_notes,
            "crowded_regions": stats.crowded_regions,
            "crowded_ticks": crowded_ticks,
            "clipped_text": clipped_text,
        },
        "warnings": all_warnings,
        "layout_issues": layout_issues,
        "clocks": clock_data,
    }
    if focused:
        report["signals"] = [
            _signal_summary(signal, end, gaps_merged) for signal in signals
        ]
        if not summary:
            report["clock_samples"] = {
                clock.name: sample_clock(d, clock, signals=signals) for clock in clocks
            }
        return report

    signal_data = [
        {
            "name": s.name,
            "label": s.label,
            "kind": s.kind,
            "width": s.width,
            "fmt": s.fmt if s.kind == "bus" else None,
            "pad": s.pad if s.kind == "bus" else None,
            "init": s.display(s.init),
            "groups": list(s.groups),
            "segments": [
                {
                    "start": format_time(t0, ts),
                    "end": format_time(t1, ts),
                    "value": s.display(v),
                }
                for t0, t1, v in s.segments(end)
            ],
        }
        for s in signals
    ]

    step_data: list[dict[str, Any]] = []
    for step in sorted(d.steps, key=lambda s: s.time):
        step_changes: list[dict[str, Any]] = []
        for sig, _old, new in step.changes:
            before = sig.value_before(step.time)
            if type(before) is type(new) and before == new:
                continue
            step_changes.append(
                {
                    "signal": sig.name,
                    "old": sig.display(before),
                    "new": sig.display(new),
                }
            )
        if step_changes:
            step_data.append(
                {
                    "time": format_time(step.time, ts),
                    "cause": step.cause,
                    "changes": step_changes,
                }
            )

    ann_data: list[dict[str, Any]] = []
    for a in d.annotations:
        if isinstance(a, Arrow):
            ann_data.append(
                {
                    "type": "arrow",
                    "src": f"{a.src.signal.name}@{format_time(a.src.time, ts)}",
                    "dst": f"{a.dst.signal.name}@{format_time(a.dst.time, ts)}",
                    "label": a.label,
                }
            )
        elif isinstance(a, Region):
            ann_data.append(
                {
                    "type": "region",
                    "row": a.row.name,
                    "start": format_time(a.start, ts),
                    "end": format_time(a.end, ts),
                    "label": a.label,
                }
            )
        elif isinstance(a, Marker):
            ann_data.append(
                {
                    "type": "marker",
                    "time": format_time(a.time, ts),
                    "label": a.label,
                }
            )
        elif isinstance(a, Measure):
            ann_data.append(
                {
                    "type": "measure",
                    "start": format_time(a.start, ts),
                    "end": format_time(a.end, ts),
                    "duration": format_time(a.end - a.start, ts),
                    "label": a.label,
                }
            )
        elif isinstance(a, Note):
            ann_data.append(
                {
                    "type": "note",
                    "target": f"{a.row.name}@{format_time(a.time, ts)}",
                    "row": a.row.name,
                    "time": format_time(a.time, ts),
                    "label": a.label,
                }
            )

    return {
        **report,
        "signals": signal_data,
        "steps": step_data,
        "clock_samples": {c.name: sample_clock(d, c, "rise") for c in clocks},
        "gaps": [
            {"start": format_time(g.start, ts), "end": format_time(g.end, ts)}
            for g in gaps_merged
        ],
        "annotations": ann_data,
        "captions": list(d.captions),
    }


def inspect_diagram(
    d: Diagram,
    fmt: Literal["text", "json"] = "text",
    extra_warnings: list[str] | None = None,
) -> str:
    """Format diagram inspection & self-check report as ``"text"`` or ``"json"``."""
    if fmt not in ("text", "json"):
        raise WaveError(f'inspect 格式只能是 "text" 或 "json"，收到的是 {fmt!r}')

    info = to_dict(d, extra_warnings=extra_warnings)
    if fmt == "json":
        return json.dumps(info, ensure_ascii=False, indent=2)
    return format_report(d, info)


def format_report(d: Diagram, info: dict[str, Any]) -> str:
    status = "OK" if info["ok"] else ("ERROR" if not info["svg_valid"] else "WARN")
    canvas = info["canvas"]
    font_tag = (
        "+".join(info["font"]["families"]) if info["font"]["families"] else "default"
    )
    lines = [
        f"[waveview check] {status} | {canvas['width']:g}x{canvas['height']:g}px | "
        f"theme={info['theme']} | font={font_tag} | end={info['end']} | svg={'valid' if info['svg_valid'] else 'INVALID'}"
    ]
    if canvas["target_width"] is not None and canvas["width_drivers"]:
        reasons = "、".join(
            _format_width_driver(drv) for drv in canvas["width_drivers"]
        )
        lines.append(
            f"宽度自适应：目标 {canvas['target_width']:g}px -> 实际 {canvas['width']:g}px（{reasons}）"
        )
    if info["diagnostic_codes"]:
        lines.append("诊断编号：" + ", ".join(info["diagnostic_codes"]))
    if info["svg_error"]:
        lines.append(f"SVG 解析失败：{info['svg_error']}")
    if info["warnings"]:
        lines.append(f"告警（{len(info['warnings'])}）：")
        for msg in info["warnings"]:
            lines.append(f"  - {msg}")
    if info["layout_issues"]:
        lines.append(f"排版诊断（{len(info['layout_issues'])}）：")
        for msg in info["layout_issues"]:
            lines.append(f"  - {msg}")

    lines.append("")
    if "steps" in info:
        lines.append("=== 时序脚本摘要 (describe) ===")
        lines.append(d.describe())
    else:
        if info["title"]:
            lines.append(f"标题：{info['title']}")
        for clock in info["clocks"]:
            lines.append(
                f"时钟 {clock['name']}  {clock['freq']}  周期 {clock['period']}"
            )
        lines.append("=== 信号统计 ===")
        for signal in info["signals"]:
            lines.append(
                f"{signal['name']}  {signal['init']} → {signal['final']}  跳变 {signal['transitions']} 次"
                f"  断轴内 {signal['hidden_transitions']} 次  窗口外赋值 {signal['outside_assignments']} 次"
            )

    samples_by_clock: dict[str, list[dict[str, Any]]] = info.get("clock_samples", {})
    if samples_by_clock and info["signals"]:
        lines.append("")
        lines.append("=== 时钟上升沿采样 (@posedge) ===")
        for clk_name, rows in samples_by_clock.items():
            if not rows:
                lines.append(f"时钟 {clk_name}：可见范围内无激活上升沿")
                continue
            lines.append(f"时钟 {clk_name}（共 {len(rows)} 拍）：")
            for row in rows:
                parts = []
                for sig_name, st in row["signals"].items():
                    val = (
                        f"{st['sampled']}→{st['after']}"
                        if st["changed"]
                        else st["sampled"]
                    )
                    parts.append(f"{sig_name}={val}")
                lines.append(
                    f"  #{row['edge']:<3} t={row['time']:<9} | {' '.join(parts)}"
                )

    return "\n".join(lines)
