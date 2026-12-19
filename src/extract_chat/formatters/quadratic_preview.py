"""Local preview for the exported quadratic-formula learning widget."""

from collections.abc import Callable
import json
from math import ceil, copysign, floor, isfinite, log10, sqrt
import re

from markdown_it import MarkdownIt

from extract_chat.formatters.math_rendering import use_math_rendering

_MARKUP = re.compile(r'<LearningViz\s+type_id="QUADRATIC_FORMULA"\s+initial_values=\{(.+)\}\s*/>')
_LIMIT = 1000
CONTROLS = '<div class="quadratic-controls" hidden '
_FORMULA = use_math_rendering(MarkdownIt()).renderInline(r"\(x=\frac{-b\pm\sqrt{b^2-4ac}}{2a}\)")


def _number(value: float) -> str:
    return f"{value:.6g}" if value else "0"


def _ticks(low: float, high: float, divisions: int) -> list[float]:
    rough = (high - low) / divisions
    magnitude = 10 ** floor(log10(rough))
    step = next((size * magnitude for size in (1, 2, 5) if size * magnitude >= rough), 10 * magnitude)
    return [index * step for index in range(ceil(low / step), floor(high / step) + 1)]


def _grid(low: float, high: float, extent: float, point: Callable[[float, float], tuple[float, float]]) -> str:
    parts = []
    for direction, ticks, line, label in (
        ("x", _ticks(-extent, extent, 10), 'x1="0" x2="0" y1="18" y2="238"', 'x="0" y="255" text-anchor="middle"'),
        ("y", _ticks(low, high, 6), 'x1="36" x2="496" y1="0" y2="0"', 'x="31" y="4" text-anchor="end"'),
    ):
        parts.append(f'<g class="quadratic-grid-{direction}">')
        for index in range(11):
            if index < len(ticks):
                tick = ticks[index]
                x, y = point(tick, tick)
                translation = f"{x:.3f} 0" if direction == "x" else f"0 {y:.3f}"
                attr, text = f'transform="translate({translation})"', _number(tick)
            else:
                attr, text = 'visibility="hidden"', ""
            parts.append(f'<g {attr}><line {line} stroke="#627083" stroke-opacity=".4"/>'
                         f'<text {label} fill="currentColor" font-size="11">{text}</text></g>')
        parts.append("</g>")
    return "".join(parts)


def render_quadratic(source: str) -> str:
    match = _MARKUP.fullmatch(source)
    if not match:
        raise ValueError("Unsupported learning widget")
    values = json.loads(match[1])
    return quadratic_preview(values)


def quadratic_preview(values: dict[str, float], ranges: dict[str, tuple[float, float, float]] | None = None) -> str:
    """Render a numeric preview shared by learning widgets and Claude."""
    if not isinstance(values, dict) or set(values) != {"a", "b", "c"} or any(
        type(v) not in (int, float) or not -_LIMIT <= v <= _LIMIT or (v and abs(v) < 1e-6)
        for v in values.values()
    ):
        raise ValueError("Unsupported coefficients")
    a, b, c = (values[key] for key in "abc")
    delta = b * b - 4 * a * c
    roots: tuple[float, ...] = ()
    if not a:
        if b:
            roots = (-c / b,)
            summary = f"Linear equation. Root: {_number(roots[0])}."
        else:
            summary = "Every x is a solution." if not c else "No solution."
    elif delta < 0:
        summary = f"Discriminant: {_number(delta)}. No real roots (two complex roots)."
    elif not delta:
        roots = (-b / (2 * a),)
        summary = f"Discriminant: 0. Repeated root: {_number(roots[0])}."
    else:
        q = -(b + copysign(sqrt(delta), b)) / 2
        roots = tuple(sorted((q / a, c / q)))
        summary = f"Discriminant: {_number(delta)}. Roots: {_number(roots[0])}, {_number(roots[1])}."
    vertex = -b / (2 * a) if a else 0
    extent = min(1e8, max(5, *(abs(x) * 1.2 for x in (vertex, *roots) if isfinite(x))))
    def y(x: float) -> float:
        return (a * x + b) * x + c
    samples = [y(-extent), y(0), y(extent), y(min(extent, max(-extent, vertex))), 0]
    lo, hi = min(samples), max(samples)
    padding = max((hi - lo) * 0.08, 0.1)
    lo, hi = lo - padding, hi + padding
    def point(x: float, y: float) -> tuple[float, float]:
        return (36 + (x / extent + 1) * 230, 18 + (hi - y) / (hi - lo) * 220)
    points = " ".join(
        f"{px:.3f},{py:.3f}" for i in range(81)
        for x in [extent * (i / 40 - 1)] for px, py in [point(x, y(x))]
    )
    axis = point(0, 0)[1]
    markers = []
    for index in range(2):
        visible = index < len(roots) and abs(roots[index]) <= extent
        x = point(roots[index], 0)[0] if visible else 0
        markers.append(f'<circle cx="{x:.3f}" cy="{axis:.3f}" r="4" fill="#5ca9ff" visibility="{"visible" if visible else "hidden"}"/>')
    attributes = [f'data-{key}="{values[key]}"' for key in "abc"]
    if ranges:
        for key in "abc":
            low, high, step = ranges[key]
            if not (-_LIMIT <= low <= values[key] <= high <= _LIMIT and low < high and 1e-6 <= step <= high - low):
                raise ValueError("Unsupported slider range")
            attributes.append(f'data-{key}-range="{float(low)} {float(high)} {float(step)}"')
    controls = CONTROLS + " ".join(attributes) + "></div>"
    return (
        '<div class="quadratic-preview"><div class="quadratic-panel"><header><strong>Quadratic formula</strong></header>'
        f'<p class="quadratic-formula">{_FORMULA}</p>'
        f'<p class="quadratic-values">a = {_number(a)}, b = {_number(b)}, c = {_number(c)}</p>'
        f'<p class="quadratic-summary" aria-live="polite">{summary}</p>{controls}</div>'
        '<svg viewBox="0 0 520 270" width="520" height="270" role="img" aria-label="Graph of the polynomial" '
        'style="max-width:100%;height:auto">'
        '<rect x="36" y="18" width="460" height="220" fill="none" stroke="#586477"/>'
        + _grid(lo, hi, extent, point) +
        f'<line class="quadratic-axis" x1="36" x2="496" y1="{axis:.3f}" y2="{axis:.3f}" stroke="#8291aa"/>'
        '<line x1="266" x2="266" y1="18" y2="238" stroke="#8291aa"/>'
        f'<polyline points="{points}" fill="none" stroke="#5ca9ff" stroke-width="2.5"/>'
        + "".join(markers) +
        '<text x="510" y="255" fill="currentColor" font-size="12">x</text>'
        '<text x="12" y="13" fill="currentColor" font-size="12">y</text></svg></div>'
    )


# Fixed script written by Extract Chat. It reads only the three numeric controls
# and sets text and SVG coordinates; the archived widget is never evaluated.
QUADRATIC_SCRIPT = """<script>
(() => {
  const fmt = n => n === 0 ? '0' : String(Number(n.toPrecision(6)));
  const ticks = (low, high, divisions) => {
    const rough = (high-low)/divisions;
    const magnitude = 10**Math.floor(Math.log10(rough));
    const step = [1, 2, 5].map(x => x*magnitude).find(x => x >= rough) ?? 10*magnitude;
    const start = Math.ceil(low/step), end = Math.floor(high/step);
    return Array.from({length:Math.max(0,end-start+1)}, (_, i) => (start+i)*step);
  };
  const grid = (card, direction, values, position) => {
    [...card.querySelector('.quadratic-grid-' + direction).children].forEach((tick, i) => {
      tick.setAttribute('visibility', i < values.length ? 'visible' : 'hidden');
      if (i >= values.length) return;
      const xy = position(values[i]);
      tick.setAttribute('transform', 'translate(' + (direction === 'x' ? xy + ' 0' : '0 ' + xy) + ')');
      tick.querySelector('text').textContent = fmt(values[i]);
    });
  };
  for (const card of document.querySelectorAll('.quadratic-preview')) {
    const controls = card.querySelector('.quadratic-controls');
    if (!controls) continue;
    const sliders = [...'abc'].map(key => {
      const label = document.createElement('label');
      const name = document.createElement('span');
      name.textContent = key;
      const value = document.createElement('output');
      const field = document.createElement('input');
      const saved = Number(controls.dataset[key]);
      const range = Math.max(5, Math.ceil(Math.abs(saved)));
      field.type = 'range';
      field.setAttribute('aria-label', key + ' coefficient');
      field.step = Number.isInteger(saved*10) ? '0.1' : 'any';
      field.min = String(-range);
      field.max = String(range);
      const limits = controls.getAttribute('data-' + key + '-range');
      if (limits) [field.min, field.max, field.step] = limits.split(' ');
      field.defaultValue = String(saved);
      value.textContent = fmt(saved);
      label.append(name, value, field);
      controls.append(label);
      return {field, value};
    });
    const fields = sliders.map(slider => slider.field);
    const reset = document.createElement('button');
    reset.type = 'button';
    reset.textContent = 'Reset';
    controls.append(reset);
    const plot = card.querySelector('polyline');
    const axis = card.querySelector('.quadratic-axis');
    const dots = [...card.querySelectorAll('circle')];
    const status = card.querySelector('.quadratic-summary');
    const update = () => {
      if (fields.some(f => f.value === '' || !f.validity.valid || !Number.isFinite(f.valueAsNumber) ||
        (f.valueAsNumber !== 0 && Math.abs(f.valueAsNumber) < 1e-6))) {
        status.textContent = 'Use values from −1000 to 1000. Nonzero values must be at least 0.000001 in magnitude.';
        return;
      }
      const [a, b, c] = fields.map(f => f.valueAsNumber);
      sliders.forEach(({field, value}) => { value.textContent = fmt(field.valueAsNumber); });
      const d = b*b - 4*a*c;
      let roots = [], summary;
      if (a === 0) {
        if (b !== 0) roots = [-c/b];
        summary = b !== 0 ? 'Linear equation. Root: ' + fmt(roots[0]) + '.' :
          (c === 0 ? 'Every x is a solution.' : 'No solution.');
      } else if (d < 0) {
        summary = 'Discriminant: ' + fmt(d) + '. No real roots (two complex roots).';
      } else if (d === 0) {
        roots = [-b/(2*a)];
        summary = 'Discriminant: 0. Repeated root: ' + fmt(roots[0]) + '.';
      } else {
        const q = -(b + (b < 0 ? -1 : 1)*Math.sqrt(d))/2;
        roots = [q/a, c/q].sort((x, y) => x-y);
        summary = 'Discriminant: ' + fmt(d) + '. Roots: ' + roots.map(fmt).join(', ') + '.';
      }
      const vertex = a === 0 ? 0 : -b/(2*a);
      const extent = Math.min(1e8, Math.max(5, ...[vertex, ...roots].filter(Number.isFinite).map(x => Math.abs(x)*1.2)));
      const y = x => (a*x+b)*x+c;
      const heights = [0, y(-extent), y(0), y(extent), y(Math.max(-extent, Math.min(extent, vertex)))];
      const lo = Math.min(...heights), hi = Math.max(...heights), pad = Math.max((hi-lo)*0.08, 0.1);
      const px = x => 36 + (x/extent+1)*230;
      const py = y => 18 + (hi+pad-y)/(hi-lo+2*pad)*220;
      const points = Array.from({length:81}, (_, i) => {
        const x = extent*(i/40-1);
        return px(x) + ',' + py(y(x));
      });
      plot.setAttribute('points', points.join(' '));
      for (const attr of ['y1', 'y2']) axis.setAttribute(attr, py(0));
      grid(card, 'x', ticks(-extent, extent, 10), px);
      grid(card, 'y', ticks(lo-pad, hi+pad, 6), py);
      dots.forEach((dot, i) => {
        const visible = i < roots.length && Math.abs(roots[i]) <= extent;
        dot.setAttribute('visibility', visible ? 'visible' : 'hidden');
        if (visible) {
          dot.setAttribute('cx', px(roots[i]));
          dot.setAttribute('cy', py(0));
        }
      });
      status.textContent = summary;
    };
    controls.addEventListener('input', update);
    reset.addEventListener('click', () => {
      fields.forEach(f => { f.value = f.defaultValue; });
      update();
    });
    card.querySelector('.quadratic-values').hidden = true;
    controls.hidden = false;
  }
})();
</script>"""
