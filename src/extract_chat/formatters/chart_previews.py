"""Offline bar and line charts with SVG fallbacks and shared Chart.js controls."""

from functools import lru_cache
from html import escape
from importlib.resources import files
import json
import math
import re

_START = re.compile(r"<Chart[ \t]+content=\{")
_COLORS = ("#75a7ff", "#65d9a5", "#f5b56b", "#d7a1ff", "#f995ac", "#71d8e8")


def read_chart(text: str, offset: int) -> tuple[object, int]:
    opening = _START.match(text, offset)
    if opening is None:
        raise ValueError("Missing chart data")
    payload, end = json.JSONDecoder().raw_decode(text, opening.end())
    closing = re.match(r"\}\s*/>", text[end:])
    if closing is None:
        raise ValueError("Unclosed chart")
    return payload, end + closing.end()


def _number(value: object) -> float:
    if type(value) not in {int, float} or abs(value) > 1e15 or not math.isfinite(value):
        raise ValueError("Unsupported chart value")
    return float(value)


def render_chart(payload: object) -> str:
    if not isinstance(payload, dict):
        raise ValueError("Expected a chart specification")
    kind = payload.get("chartType")
    x_key, series, rows = (payload.get(k) for k in ("xKey", "series", "data"))
    if kind not in ("bar", "line") or not isinstance(x_key, str) or not isinstance(series, list) or not isinstance(rows, list):
        raise ValueError("Unsupported chart specification")
    if not 1 <= len(series) <= len(_COLORS) or not 1 <= len(rows) <= 60:
        raise ValueError("Chart preview limits exceeded")
    if any(not isinstance(item, dict) or not isinstance(item.get("dataKey"), str) for item in series):
        raise ValueError("Missing series key")
    if any(not isinstance(row, dict) or type(row.get(x_key)) not in {str, int, float} for row in rows):
        raise ValueError("Missing chart label")
    keys = [item["dataKey"] for item in series]
    names = [str(item.get("label") or key) for item, key in zip(series, keys, strict=True)]
    labels = [str(row[x_key]) for row in rows]
    values = [[_number(row[key]) if row.get(key) is not None else None for key in keys] for row in rows]
    populated = [value for row in values for value in row if value is not None]
    if not populated:
        raise ValueError("Chart has no values")
    low = _number(payload["yAxisMin"]) if payload.get("yAxisMin") is not None else min(0.0, *populated)
    high = _number(payload["yAxisMax"]) if payload.get("yAxisMax") is not None else max(0.0, *populated)
    if high < low or any(not low <= value <= high for value in populated):
        raise ValueError("Chart bounds exclude data")
    if high == low:
        high = low + 1.0

    horizontal = kind == "bar" and payload.get("layout") == "vertical"
    left, top, width = (155 if horizontal else 58), 18, (545 if horizontal else 642)
    height = max(180, len(rows) * 24) if horizontal else 238
    fraction = lambda value: (value - low) / (high - low)
    x_at = lambda value: left + fraction(value) * width
    y_at = lambda value: top + height - fraction(value) * height
    baseline = min(high, max(low, 0.0))
    group = (height if horizontal else width) / len(rows)
    marks: list[str] = []

    for i in range(5):
        value = low + (high - low) * i / 4
        if horizontal:
            x = x_at(value)
            marks.append(f'<path d="M{x:.1f} {top}v{height}" stroke="currentColor" opacity=".2"/>')
            marks.append(f'<text x="{x:.1f}" y="{top + height + 16}" text-anchor="middle">{value:.4g}</text>')
        else:
            y = y_at(value)
            marks.append(f'<path d="M{left} {y:.1f}h{width}" stroke="currentColor" opacity=".2"/>')
            marks.append(f'<text x="{left - 7}" y="{y + 4:.1f}" text-anchor="end">{value:.4g}</text>')

    for i, label in enumerate(labels):
        if horizontal:
            marks.append(f'<text x="{left - 8}" y="{top + (i + .5) * group + 4:.1f}" text-anchor="end">{escape(_shorten(label, 22))}</text>')
        elif i % max(1, math.ceil(len(labels) / 8)) == 0:
            marks.append(f'<text x="{left + (i + .5) * group:.1f}" y="{top + height + 16}" text-anchor="middle">{escape(_shorten(label, 13))}</text>')

    for index, color in enumerate(_COLORS[:len(series)]):
        if kind == "line":
            points: list[str] = []
            for row_index, row in enumerate(values):
                value = row[index]
                if value is None:
                    _line(marks, points, color)
                    points = []
                    continue
                x, y = left + (row_index + .5) * group, y_at(value)
                points.append(f"{x:.1f},{y:.1f}")
                marks.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{color}"/>')
            _line(marks, points, color)
        else:
            bar = group * .74 / len(series)
            for row_index, row in enumerate(values):
                value = row[index]
                if value is None:
                    continue
                pos = (row_index + .13) * group + index * bar
                if horizontal:
                    x, y = min(x_at(value), x_at(baseline)), top + pos
                    w, h = abs(x_at(value) - x_at(baseline)), bar
                else:
                    x, y = left + pos, min(y_at(value), y_at(baseline))
                    w, h = bar, abs(y_at(value) - y_at(baseline))
                marks.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" fill="{color}"/>')

    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    title = escape(str(meta.get("title") or ("Bar chart" if kind == "bar" else "Line chart")))
    description = escape(str(meta.get("description") or ""))
    legend = "".join(f'<span><span style="color:{color}">●</span> {escape(name)}</span>' for name, color in zip(names, _COLORS))
    headers = "".join(f'<th scope="col">{escape(label)}</th>' for label in [x_key, *names])
    table_rows = "".join(
        "<tr>" + "".join(f"<td>{escape(str(row[key])) if row.get(key) is not None else '—'}</td>" for key in (x_key, *keys)) + "</tr>"
        for row in rows
    )
    return (
        f'<figure class="exported-chart" data-kind="{kind}" data-axis="{"y" if horizontal else "x"}" '
        f'data-min="{low}" data-max="{high}"><figcaption><strong>{title}</strong>'
        + (f"<div>{description}</div>" if description else "")
        + f'</figcaption><div class="chart-legend">{legend}</div>'
        + f'<svg viewBox="0 0 720 {top + height + 25}" width="100%" role="img" aria-label="{title}" '
        + 'fill="currentColor" font-size="11" style="max-height:38rem">'
        + "".join(marks)
        + f'</svg><details><summary>Chart data</summary><table><thead><tr>{headers}</tr></thead>'
        + f'<tbody>{table_rows}</tbody></table></details></figure>'
    )


def _shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _line(marks: list[str], points: list[str], color: str) -> None:
    if len(points) > 1:
        marks.append(f'<polyline points="{" ".join(points)}" fill="none" stroke="{color}" stroke-width="2"/>')


@lru_cache(maxsize=1)
def chart_library() -> str:
    vendor = files("extract_chat").joinpath("vendor")
    license_text = vendor.joinpath("Chart.js-LICENSE.txt").read_text(encoding="utf-8")
    library = vendor.joinpath("chart.umd.js").read_text(encoding="utf-8")
    return f"<script>/*{license_text}*/\n{library}\n</script>\n"


# Read the validated table, not archived JavaScript or provider-supplied options.
CHART_SCRIPT = """
<script>
for (const card of document.querySelectorAll('figure.exported-chart')) {
  const svg = card.querySelector('svg'), legend = card.querySelector('.chart-legend');
  const table = card.querySelector('table');
  const {kind, axis, min, max} = card.dataset;
  if (!svg || !legend || !table || !['bar', 'line'].includes(kind)) continue;
  const rows = Array.from(table.tBodies[0].rows);
  const labels = rows.map(row => row.cells[0].textContent);
  const datasets = Array.from(legend.children, (entry, i) => {
    const color = entry.firstElementChild.style.color;
    return {
      label: table.tHead.rows[0].cells[i + 1].textContent,
      data: rows.map(row => {
        const value = row.cells[i + 1].textContent;
        return value === '—' ? null : Number(value);
      }),
      backgroundColor: color, borderColor: color, borderWidth: kind === 'line' ? 2 : 0
    };
  });
  const panel = document.createElement('div'), canvas = document.createElement('canvas');
  panel.className = 'chart-interactive';
  panel.style.position = 'relative';
  panel.style.height = axis === 'y' ? Math.max(280, rows.length * 25 + 65) + 'px' : 'clamp(260px, 38vw, 340px)';
  canvas.setAttribute('role', 'img');
  canvas.setAttribute('aria-label', svg.getAttribute('aria-label'));
  panel.append(canvas);
  svg.before(panel);
  const ink = '#dee7ff', numeric = axis === 'y' ? 'x' : 'y';
  try {
    new Chart(canvas, {
      type: kind, data: {labels, datasets},
      options: {
        indexAxis: axis, responsive: true, maintainAspectRatio: false, animation: false,
        interaction: {mode: 'index', axis, intersect: false},
        plugins: {legend: {align: 'start', labels: {color: ink, usePointStyle: true, boxHeight: 9, font: {size: 14}}}},
        scales: {
          [axis]: {ticks: {color: ink}, grid: {display: false}},
          [numeric]: {min: Number(min), max: Number(max), ticks: {color: ink}, grid: {color: '#354154'}}
        }
      }
    });
    svg.style.display = legend.style.display = 'none';
  } catch {
    panel.remove();
  }
}
</script>
"""
