"""Preview Claude drawings and charts from saved data, never widget scripts."""

from __future__ import annotations

from base64 import b64encode
from html import escape
from html.parser import HTMLParser
import json
import re
from xml.etree import ElementTree

from extract_chat.formatters.chart_previews import render_chart
from extract_chat.formatters.quadratic_preview import quadratic_preview
from extract_chat.schemas.render_models import ToolActivityItem


CHART_MARKER = '<figure class="claude-threshold"'
_SERIES = re.compile(
    r"labels:\s*(\w+)\s*,\s*datasets:\s*\[\s*\{\s*data:\s*(\w+)\.slice\(\)"
)
_STRING = re.compile(r''' '([^'\\\r\n]*)' | "([^"\\\r\n]*)" ''', re.VERBOSE)


class _Controls(HTMLParser):
    """Read the control parameters without copying markup or event handlers."""

    def __init__(self) -> None:
        super().__init__()
        self.slider: dict[str, str | None] = {}
        self.reset = False
        self.coefficients: dict[str, dict[str, str | None]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        key = attributes.get("id")
        if tag == "input" and attributes.get("type") == "range" and key in ("sa", "sb", "sc"):
            self.coefficients[key[1]] = attributes
        if tag == "input" and attributes.get("type") == "range" and attributes.get("id") == "min":
            self.slider = attributes
        if tag == "button" and attributes.get("id") == "reset":
            self.reset = True


def _array(code: str, name: str) -> str:
    match = re.search(r"\bconst\s+" + re.escape(name) + r"\s*=\s*\[([^\[\]]{1,8192})\]\s*;", code)
    return match[1].strip() if match else ""


def _preview(code: str) -> str:
    if len(code) > 256_000 or "new Chart(" not in code or not re.search(r"""type:\s*['"]bar['"]""", code):
        return ""
    series = _SERIES.search(code)
    if not series or not re.search(
        re.escape(series[2]) + r"\.map\((\w+)\s*=>\s*\1\s*>=\s*minVal\s*\?\s*\1\s*:\s*null\)", code
    ):
        return ""
    raw = _array(code, series[1])
    if not re.fullmatch(rf"(?:{_STRING.pattern})(?:\s*,\s*(?:{_STRING.pattern}))*", raw, re.VERBOSE):
        return ""
    names = [a or b for a, b in _STRING.findall(raw)]
    numbers = [v.strip() for v in _array(code, series[2]).split(",")]
    if not 1 <= len(names) == len(numbers) <= 50 or not all(re.fullmatch(r"[0-9]{1,9}", v) for v in numbers):
        return ""
    values = [int(v) for v in numbers]
    controls = _Controls()
    try:
        controls.feed(code)
    except (AssertionError, ValueError):
        return ""
    maximum = controls.slider.get("max") or ""
    if (not re.fullmatch(r"[1-9][0-9]{0,8}", maximum) or max(values) > int(maximum)
            or controls.slider.get("min") != "0" or controls.slider.get("step", "1") != "1"
            or controls.slider.get("value") != "0"):
        return ""
    totals = "shownTotal" in code and " of $" in code
    count = re.search(r"Showing \d+ of \d+ ([a-zA-Z]+)", code)
    if not (totals or count) or "Minimum revenue" not in code or "$" not in code:
        return ""
    unit = count[1] if count and not totals else ""
    reset = ('<button type="button" style="font:inherit;color:inherit;background:#243552;'
             'border:1px solid #536c90;border-radius:6px;padding:.25rem .8rem;cursor:pointer">Reset</button>'
             if controls.reset else "")
    rows = "".join(
        f'<li><span>{escape(name)}</span>: $<b>{value}</b></li>' for name, value in zip(names, values)
    ).encode("ascii", "xmlcharrefreplace").decode("ascii")
    return (
        f'{CHART_MARKER} data-unit="{unit}" style="margin:1rem 0;padding:1rem;background:#121a27;color:#dee7ff;border-radius:10px">'
        '<figcaption style="font-weight:600;margin-bottom:.6rem">Revenue by item · interactive preview</figcaption>'
        f'<ul>{rows}</ul>'
        '<div hidden><div style="display:flex;align-items:center;gap:1rem;flex-wrap:wrap">'
        '<label style="display:flex;align-items:center;flex:1;gap:.6rem;flex-wrap:wrap">Minimum revenue '
        f'<input aria-label="Minimum revenue in dollars" type="range" min="0" max="{maximum}" step="1" value="0" '
        f'style="flex:1;min-width:7rem;accent-color:#338ced"><output style="min-width:2rem">$0</output></label>{reset}</div>'
        '<p role="status"></p><div style="position:relative;height:300px">'
        '<canvas role="img" aria-label="Revenue in dollars"></canvas></div></div></figure>'
    )


def _drawing(code: str) -> str:
    # Only a standalone, static drawing. Keep its XML out of the transcript DOM.
    if "<!" in code or "<?" in code:
        return ""
    root = ElementTree.fromstring(code)
    ns = "{http://www.w3.org/2000/svg}"
    if root.tag != ns + "svg":
        return ""
    shapes = {"svg", "g", "title", "desc", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "text"}
    for node in root.iter():
        if node.tag.removeprefix(ns) not in shapes or any(
            key.lower().startswith("on") or key.endswith("href") or key == "style" or "url(" in value.lower()
            for key, value in node.attrib.items()
        ):
            return ""
    alt = escape(root.findtext(ns + "title") or "Claude illustration")
    data = b64encode(code.encode("utf-8")).decode("ascii")
    return (f'<figure class="claude-drawing"><img alt="{alt}" src="data:image/svg+xml;base64,{data}" '
            'style="display:block;width:100%;max-width:680px;margin:auto"></figure>')


def _widget(code: str) -> str:
    if len(code) > 256_000:
        return ""
    if code.lstrip().startswith("<svg"):
        return _drawing(code)
    if re.search(r"\ba\s*\*\s*x\s*\*\s*x\s*\+\s*b\s*\*\s*x\s*\+\s*c\b", code):
        controls = _Controls()
        controls.feed(code)
        if set(controls.coefficients) != set("abc"):
            return ""
        values, ranges = {}, {}
        for key, attrs in controls.coefficients.items():
            values[key] = float(attrs.get("value") or "nan")
            ranges[key] = (float(attrs.get("min") or "nan"), float(attrs.get("max") or "nan"),
                           float(attrs.get("step", "1") or "nan"))
        return quadratic_preview(values, ranges)
    return _preview(code)


def _native_chart(payload: dict) -> str:
    axis, series = payload.get("x_axis"), payload.get("series")
    labels = axis.get("data") if isinstance(axis, dict) else None
    if not isinstance(labels, list) or not 1 <= len(labels) <= 60 or not isinstance(series, list) or not 1 <= len(series) <= 6:
        return ""
    rows = [{"Category": label} for label in labels]
    keys = []
    for index, item in enumerate(series):
        values = item.get("values") if isinstance(item, dict) else None
        if not isinstance(values, list) or len(values) != len(rows):
            return ""
        key = f"series{index}"
        keys.append({"dataKey": key, "label": item.get("name")})
        for row, value in zip(rows, values):
            row[key] = value
    return render_chart({"chartType": payload.get("style"), "xKey": "Category",
                         "meta": {"title": payload.get("title")}, "data": rows, "series": keys})


def render_claude_charts(tools: list[ToolActivityItem]) -> list[str]:
    previews = []
    for item in tools:
        name = item.metadata.get("tool_name")
        if (item.category != "tool_call" or item.metadata.get("source") != "claude"
                or name not in ("visualize:show_widget", "chart_display_v0")):
            continue
        try:
            payload = json.loads(item.content)
            if not isinstance(payload, dict):
                continue
            if name == "chart_display_v0":
                preview = _native_chart(payload)
            else:
                code = payload.get("widget_code")
                preview = _widget(code) if isinstance(code, str) else ""
        except (TypeError, ValueError, RecursionError, ElementTree.ParseError, AssertionError):
            continue
        if preview:
            previews.append(preview.encode("ascii", "xmlcharrefreplace").decode("ascii"))
    return previews


THRESHOLD_SCRIPT = """
<script>
for (const card of document.querySelectorAll('figure.claude-threshold')) {
  const list = card.querySelector('ul'), panel = card.querySelector('div');
  const labels = Array.from(list.querySelectorAll('span'), el => el.textContent);
  const amounts = Array.from(list.querySelectorAll('b'), el => Number(el.textContent));
  const sum = values => values.reduce((a, v) => a + v, 0);
  const slider = panel.querySelector('input'), canvas = panel.querySelector('canvas');
  const unit = card.dataset.unit;
  const ink = '#dee7ff';
  panel.hidden = false;
  const chart = new Chart(canvas, {
    type: 'bar',
    data: {labels, datasets: [{data: amounts, backgroundColor: '#338ced', maxBarThickness: 36, borderRadius: 4}]},
    options: {
      responsive: true, maintainAspectRatio: false, animation: false,
      layout: {padding: {top: 22}},
      plugins: {legend: {display: false}, tooltip: {callbacks: {label: item => '$' + item.parsed.y}}},
      scales: {
        y: {min: 0, max: Number(slider.max), ticks: {color: ink, callback: v => '$' + v}, grid: {color: '#2b394f'}},
        x: {ticks: {color: ink}, grid: {display: false}}
      }
    },
    plugins: [{id: 'threshold', afterDatasetsDraw(c) {
      const {ctx, chartArea, scales} = c;
      ctx.save();
      ctx.font = '13px sans-serif';
      ctx.fillStyle = ink;
      ctx.textAlign = 'center';
      c.getDatasetMeta(0).data.forEach((bar, i) => {
        const value = c.data.datasets[0].data[i];
        if (value !== null) ctx.fillText('$' + value, bar.x, bar.y - 7);
      });
      if (+slider.value > 0) {
        const y = scales.y.getPixelForValue(+slider.value);
        ctx.strokeStyle = '#a9bddb';
        ctx.setLineDash([6, 4]);
        ctx.beginPath();
        ctx.moveTo(chartArea.left, y);
        ctx.lineTo(chartArea.right, y);
        ctx.stroke();
      }
      ctx.restore();
    }}]
  });
  function update() {
    const min = +slider.value;
    const kept = amounts.map(v => v >= min ? v : null);
    const count = kept.filter(v => v !== null).length;
    panel.querySelector('output').textContent = '$' + min;
    panel.querySelector('p').textContent = unit
      ? (count ? 'Showing ' + count + ' of ' + amounts.length + ' ' + unit : 'No ' + unit + ' at or above $' + min)
      : '$' + sum(kept) + ' of $' + sum(amounts) + ' shown';
    canvas.setAttribute('aria-label', labels.map((name, i) => kept[i] === null ? '' : name + ' $' + kept[i]).filter(Boolean).join(', ') || 'No bars shown');
    chart.data.datasets[0].data = kept;
    chart.update();
  }
  slider.addEventListener('input', update);
  panel.querySelector('button')?.addEventListener('click', () => { slider.value = 0; update(); });
  update();
  list.hidden = true;
}
</script>
"""
