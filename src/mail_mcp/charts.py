"""Server-rendered charts.

No charting library and no script: the page ships finished markup, which keeps
the strict Content-Security-Policy intact and works with scripting off.

The bars are HTML, not SVG. A scaled SVG shrinks its own labels, so on a phone
an SVG chart turns into an unreadable thumbnail; HTML bars reflow while the
text keeps its size. Since a strict CSP also forbids inline ``style``
attributes, the magnitudes ride on pre-generated utility classes (``v0``-``v100``)
that :mod:`mail_mcp.assets` emits once.

The marks follow a fixed spec: a bar never fills its slot, the data end is
rounded and the baseline square, 2px of surface separates touching segments
instead of a stroke, gridlines are recessive, values are labelled selectively
rather than on every mark, and text wears text tokens rather than the series
colour. Every chart names its series in words, carries a description for
screen readers, and is followed by the same numbers as a table.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from html import escape


def _esc(value: object) -> str:
    return escape(str(value), quote=True)


def _pct(value: float, total: float) -> int:
    """A percentage snapped to the utility-class grid."""
    if total <= 0:
        return 0
    return max(0, min(100, round(value / total * 100)))


def _nice_ceiling(value: int) -> int:
    """A clean axis top: 1, 2, 5, 10, 20, 50, 100..."""
    if value <= 5:
        return max(1, value)
    step = 1
    while step * 10 < value:
        step *= 10
    for factor in (1, 2, 5, 10):
        if step * factor >= value:
            return step * factor
    return value


@dataclass
class DayPoint:
    label: str  # axis label, e.g. "22"
    full: str  # accessible label, e.g. "2026-09-22"
    ok: int
    failed: int

    @property
    def total(self) -> int:
        return self.ok + self.failed


def daily_activity_chart(
    days: Sequence[DayPoint],
    *,
    title: str,
    unit: str = "day",
    names: tuple[str, str] = ("Succeeded", "Failed or refused"),
    empty: str = "",
) -> str:
    """Calls per day (or hour, week, month), successes and failures stacked.

    Two series, so the legend is always there and both are named; colour only
    reinforces what the words already say. ``names`` renames them (mail
    received and spam use the same chart), the second being the alert one.
    """
    if not days or not any(day.total for day in days):
        return f'<p class="muted">{_esc(empty)}</p>' if empty else (
            '<p class="muted">No activity in this period yet. Once an agent starts '
            "using a connector, its volume shows up here.</p>"
        )
    ok_name, alert_name = names

    top = _nice_ceiling(max(day.total for day in days))
    peak = max(range(len(days)), key=lambda index: days[index].total)
    label_every = max(1, len(days) // 7)

    midpoint = top // 2
    scale = (
        f"<span>{top}</span><span>{midpoint}</span><span>0</span>"
        if 0 < midpoint < top
        else f"<span>{top}</span><span>0</span>"
    )

    columns = []
    for index, day in enumerate(days):
        # Two levels: the column's height is the day against the axis, and each
        # segment's height is its share of that column.
        column_height = _pct(day.total, top)
        segments = []
        # A floor keeps a lone failure from rounding away; the exact count is in
        # the tooltip and the table, so it costs a little area, not the truth.
        # Whatever it takes comes out of the success segment, so the two always
        # add up to the column.
        alert_share = max(6, _pct(day.failed, day.total)) if day.failed else 0
        if day.failed:
            gap = " gapped" if day.ok else ""
            segments.append(f'<span class="seg seg-alert v{alert_share}{gap}"></span>')
        if day.ok:
            share = 100 - alert_share
            segments.append(
                f'<span class="seg seg-ok v{share}{"" if day.failed else " capped"}"></span>'
            )
        value = (
            f'<span class="col-value">{day.total:,}</span>'
            if index == peak and day.total
            else ""
        )
        columns.append(
            f'<div class="slot" title="{_esc(day.full)}: {day.ok:,} {_esc(ok_name.lower())}, '
            f'{day.failed:,} {_esc(alert_name.lower())}">'
            f'<span class="col v{column_height}">{value}{"".join(segments)}</span></div>'
        )

    axis = "".join(
        f'<span class="tick">{_esc(day.label) if index % label_every == 0 else ""}</span>'
        for index, day in enumerate(days)
    )
    rows = "".join(
        f'<tr><th scope="row">{_esc(day.full)}</th><td>{day.ok:,}</td><td>{day.failed:,}</td></tr>'
        for day in days
    )
    total_ok = sum(day.ok for day in days)
    total_failed = sum(day.failed for day in days)

    return f"""
<figure class="chart">
  <figcaption>{_esc(title)}</figcaption>
  <p class="legend">
    <span><span class="key key-ok"></span>{_esc(ok_name)}</span>
    <span><span class="key key-alert"></span>{_esc(alert_name)}</span>
  </p>
  <div class="plot" role="img" aria-label="{_esc(title)}: {total_ok:,} {_esc(ok_name.lower())}
    and {total_failed:,} {_esc(alert_name.lower())} over {len(days)} {_esc(unit)}s, peaking at
    {days[peak].total:,} on {_esc(days[peak].full)}.">
    <div class="scale" aria-hidden="true">{scale}</div>
    <div class="cols">{"".join(columns)}</div>
    <div class="axis" aria-hidden="true">{axis}</div>
  </div>
  <details class="chart-data">
    <summary>See the numbers</summary>
    <div class="table-wrap"><table>
      <caption class="sr-only">{_esc(title)}</caption>
      <thead><tr><th scope="col">{_esc(unit.capitalize())}</th>
        <th scope="col">{_esc(ok_name)}</th>
        <th scope="col">{_esc(alert_name)}</th></tr></thead>
      <tbody>{rows}</tbody>
    </table></div>
  </details>
</figure>"""


def tool_usage_chart(
    counts: Sequence[tuple[str, int]],
    *,
    title: str,
    column: str = "Tool",
    value_name: str = "Calls",
    unit: str = "call(s)",
    wide_labels: bool = False,
) -> str:
    """Ranked horizontal bars (tools, mailboxes...). One series, so no legend.

    ``wide_labels`` gives the labels more room, for addresses and domains.
    """
    if not counts:
        return ""
    top = max(count for _, count in counts)
    wide = (" wide-values" if top >= 1000 else "") + (" wide-labels" if wide_labels else "")
    rows = "".join(
        f'<div class="bar-row">'
        f'<span class="bar-label">{_esc(tool)}</span>'
        f'<span class="bar-track" title="{_esc(tool)}: {count:,} {_esc(unit)}">'
        f'<span class="bar w{max(1, _pct(count, top))}"></span></span>'
        f'<span class="bar-value">{count:,}</span>'
        f"</div>"
        for tool, count in counts
    )
    table_rows = "".join(
        f'<tr><th scope="row">{_esc(tool)}</th><td>{count:,}</td></tr>'
        for tool, count in counts
    )
    return f"""
<figure class="chart">
  <figcaption>{_esc(title)}</figcaption>
  <div class="bars{wide}" role="img" aria-label="{_esc(title)}: {_esc(counts[0][0])} leads
    with {counts[0][1]:,} {_esc(unit)}, out of {len(counts)} shown.">{rows}</div>
  <details class="chart-data">
    <summary>See the numbers</summary>
    <div class="table-wrap"><table>
      <caption class="sr-only">{_esc(title)}</caption>
      <thead><tr><th scope="col">{_esc(column)}</th>
        <th scope="col">{_esc(value_name)}</th></tr></thead>
      <tbody>{table_rows}</tbody>
    </table></div>
  </details>
</figure>"""


def sparkline(values: Sequence[int], *, label: str) -> str:
    """A connector's last fortnight, small enough to sit in a card header.

    This one stays SVG: it carries no text, so scaling it costs nothing.
    """
    if not values or not any(values):
        return ""
    width, height = 110, 22
    top = max(values)
    slot = width / len(values)
    bar_w = max(2.0, slot - 2)
    marks = []
    for index, value in enumerate(values):
        if not value:
            continue
        bar_h = max(2.0, (value / top) * (height - 2))
        x = index * slot
        marks.append(
            f'<rect class="c-ok" x="{x:.2f}" y="{height - bar_h:.2f}" '
            f'width="{bar_w:.2f}" height="{bar_h:.2f}" rx="1.5"/>'
        )
    return (
        f'<svg class="c-spark" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="{_esc(label)}">{"".join(marks)}</svg>'
    )


@dataclass
class Point:
    label: str  # short, under the axis
    full: str  # in the tooltip and the table
    value: int


def column_chart(
    points: Sequence[Point],
    *,
    title: str,
    value_name: str,
    unit: str,
    column: str,
    label_every: int | None = None,
) -> str:
    """One series in columns (mail received per month). No legend: the title names it.

    ``label_every=1`` prints every label as given, for points whose labels were
    already thinned (a year at each January, a month at each quarter).
    """
    if not points or not any(point.value for point in points):
        return ""
    top = _nice_ceiling(max(point.value for point in points))
    peak = max(range(len(points)), key=lambda index: points[index].value)
    label_every = label_every or max(1, len(points) // 8)
    midpoint = top // 2
    scale = (
        f"<span>{top:,}</span><span>{midpoint:,}</span><span>0</span>"
        if 0 < midpoint < top
        else f"<span>{top:,}</span><span>0</span>"
    )
    columns = []
    for index, point in enumerate(points):
        value = (
            f'<span class="col-value">{point.value:,}</span>' if index == peak else ""
        )
        segment = (
            '<span class="seg seg-ok capped v100"></span>' if point.value else ""
        )
        columns.append(
            f'<div class="slot" title="{_esc(point.full)}: {point.value:,} {_esc(unit)}">'
            f'<span class="col v{_pct(point.value, top)}">{value}{segment}</span></div>'
        )
    axis = "".join(
        f'<span class="tick">{_esc(point.label) if index % label_every == 0 else ""}</span>'
        for index, point in enumerate(points)
    )
    rows = "".join(
        f'<tr><th scope="row">{_esc(point.full)}</th><td>{point.value:,}</td></tr>'
        for point in points
    )
    return f"""
<figure class="chart">
  <figcaption>{_esc(title)}</figcaption>
  <div class="plot" role="img" aria-label="{_esc(title)}: {sum(p.value for p in points):,}
    {_esc(unit)} over {len(points)} {_esc(column.lower())}s, the most in
    {_esc(points[peak].full)} with {points[peak].value:,}.">
    <div class="scale" aria-hidden="true">{scale}</div>
    <div class="cols">{"".join(columns)}</div>
    <div class="axis" aria-hidden="true">{axis}</div>
  </div>
  <details class="chart-data">
    <summary>See the numbers</summary>
    <div class="table-wrap"><table>
      <caption class="sr-only">{_esc(title)}</caption>
      <thead><tr><th scope="col">{_esc(column)}</th>
        <th scope="col">{_esc(value_name)}</th></tr></thead>
      <tbody>{rows}</tbody>
    </table></div>
  </details>
</figure>"""


def line_chart(
    points: Sequence[Point], *, title: str, value_name: str, unit: str, note: str = ""
) -> str:
    """A count over time, as a line. The scale fits the values and does not start
    at zero: a mailbox of 48,000 messages gaining 300 would otherwise be flat.
    ``note`` says, under the plot, how the values were worked out.
    """
    if len(points) < 2:
        return ""
    values = [point.value for point in points]
    low, high = min(values), max(values)
    pad = max(1, round((high - low) * 0.1))
    low, high = max(0, low - pad), high + pad
    width, height = 600.0, 160.0
    step = width / (len(points) - 1)

    def y(value: int) -> float:
        return height - (value - low) / (high - low) * height

    coords = " ".join(
        f"{index * step:.1f},{y(point.value):.1f}" for index, point in enumerate(points)
    )
    area = f"0,{height:.0f} {coords} {width:.0f},{height:.0f}"
    hits = "".join(
        f'<rect class="hit" x="{max(0.0, index * step - step / 2):.1f}" y="0" '
        f'width="{step:.1f}" height="{height:.0f}">'
        f"<title>{_esc(point.full)}: {point.value:,} {_esc(unit)}</title></rect>"
        for index, point in enumerate(points)
    )
    middle = (low + high) // 2
    rows = "".join(
        f'<tr><th scope="row">{_esc(point.full)}</th><td>{point.value:,}</td></tr>'
        for point in reversed(points)
    )
    first, last = points[0], points[-1]
    change = last.value - first.value
    return f"""
<figure class="chart">
  <figcaption>{_esc(title)}</figcaption>
  <div class="plot line-plot" role="img" aria-label="{_esc(title)}: from {first.value:,} on
    {_esc(first.full)} to {last.value:,} on {_esc(last.full)}, {change:+,} {_esc(unit)}.">
    <div class="scale" aria-hidden="true">
      <span>{high:,}</span><span>{middle:,}</span><span>{low:,}</span></div>
    <svg class="line-svg" viewBox="0 0 {width:.0f} {height:.0f}" preserveAspectRatio="none"
      aria-hidden="true">
      <polygon class="c-area" points="{area}"/>
      <polyline class="c-line" points="{coords}"/>
      {hits}
    </svg>
    <div class="axis axis-ends" aria-hidden="true">
      <span>{_esc(first.label)}</span><span>{_esc(last.label)}</span></div>
  </div>
  {f'<p class="chart-note">{_esc(note)}</p>' if note else ""}
  <details class="chart-data">
    <summary>See the numbers</summary>
    <div class="table-wrap"><table>
      <caption class="sr-only">{_esc(title)}</caption>
      <thead><tr><th scope="col">Day</th><th scope="col">{_esc(value_name)}</th></tr></thead>
      <tbody>{rows}</tbody>
    </table></div>
  </details>
</figure>"""


WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def week_heatmap(grid: Sequence[Sequence[int]], *, title: str, unit: str, zone: str) -> str:
    """Weekday by hour, darker where there is more. Counts are in every cell for
    screen readers and in the tooltips; the shade only orders them.
    """
    top = max((value for row in grid for value in row), default=0)
    if not top:
        return ""
    head = "".join(
        f'<th scope="col">{hour if hour % 6 == 0 else ""}'
        f'{"" if hour % 6 == 0 else f"<span class=sr-only>{hour}</span>"}</th>'
        for hour in range(24)
    )
    body = []
    for day, row in zip(WEEKDAYS, grid, strict=False):
        cells = "".join(
            f'<td class="h{0 if not value else max(1, -(-5 * value // top))}" '
            f'title="{day} {hour:02d}:00: {value:,} {_esc(unit)}">'
            f'<span class="sr-only">{value:,}</span></td>'
            for hour, value in enumerate(row)
        )
        body.append(f'<tr><th scope="row">{day}</th>{cells}</tr>')
    shades = "".join(f'<span class="h{level}"></span>' for level in range(1, 6))
    busiest_day, busiest_hour = max(
        ((d, h) for d in range(7) for h in range(24)), key=lambda dh: grid[dh[0]][dh[1]]
    )
    return f"""
<figure class="chart">
  <figcaption>{_esc(title)}</figcaption>
  <p class="legend">Hours in {_esc(zone)}. Busiest: {WEEKDAYS[busiest_day]} {busiest_hour:02d}:00,
    {grid[busiest_day][busiest_hour]:,} {_esc(unit)}.
    <span class="heat-key" aria-hidden="true">Fewer{shades}More</span></p>
  <div class="table-wrap"><table class="heat">
    <caption class="sr-only">{_esc(title)}, {_esc(unit)} by weekday and hour</caption>
    <thead><tr><th scope="col"><span class="sr-only">Day</span></th>{head}</tr></thead>
    <tbody>{"".join(body)}</tbody>
  </table></div>
</figure>"""
