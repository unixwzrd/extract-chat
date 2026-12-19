"""Standalone HTML attachment cards and one offline viewer per transcript."""

from base64 import b64encode
from html import escape
import json
from pathlib import PurePosixPath
import re

from extract_chat.formatters.display_links import is_image_artifact
from extract_chat.i18n import tr
from extract_chat.schemas.render_models import MediaItem


def attachment_card(item: MediaItem) -> str:
    """The filename always downloads; the thumbnail works as a link without JS."""
    url = item.url or ""
    href = escape(url, quote=True)
    label = escape(item.label)
    suffix = PurePosixPath(url).suffix.lower()
    page = item.metadata.get("pdf_page_png")
    preview = ""
    if suffix == ".pdf" and page:
        preview = f'data:image/png;base64,{escape(str(page), quote=True)}'
    elif is_image_artifact(url, str(item.metadata.get("mime_type") or "")):
        preview = href
    rows = item.metadata.get("table_rows")
    if suffix == ".tsv" and rows:
        # Keep literal data out of transcript normalization and the live DOM until opened.
        payload = b64encode(json.dumps(rows, ensure_ascii=True, separators=(",", ":")).encode("ascii")).decode("ascii")
        face = (f'<a class="attachment-thumb" data-preview="table" href="{href}" download '
                f'data-rows="{payload}" aria-label="{escape(tr("View table"))}: {label}">'
                f'TSV <span>{escape(tr("View table"))}</span></a>')
    elif preview:
        kind = "pdf" if suffix == ".pdf" else "image"
        face = (f'<a href="{href}" class="attachment-thumb" data-preview="{kind}">'
                f'<img src="{preview}" alt="{label}" loading="lazy" decoding="async"></a>')
    else:
        badge = suffix[1:].upper() if re.fullmatch(r"\.[a-z0-9]{1,8}", suffix) else tr("File")
        if suffix == ".pdf":
            face = f'<a href="{href}" class="attachment-thumb" aria-label="{escape(tr("Open PDF in new tab"))}">PDF ↗</a>'
        else:
            face = f'<a href="{href}" download class="attachment-thumb">{escape(badge)}</a>'
    return f'{face}<a href="{href}" download class="attachment-name">{label}</a>'


STYLE = """
.attachment-strip { display:flex; flex-wrap:wrap; gap:12px; margin:10px 0; align-items:start; }
.attachment-strip > * { min-width:0; max-width:100%; }
.attachment-card {
  width:152px; box-sizing:border-box; padding:6px; border:1px solid #879fc64d;
  border-radius:12px; background:#8297b50e; break-inside:avoid; overflow-wrap:anywhere;
}
.attachment-thumb {
  display:flex; align-items:center; justify-content:center; height:104px; overflow:hidden;
  background:#8192af19; border-radius:7px; text-decoration:none; font:600 15px system-ui;
}
.attachment-thumb img { width:100%; height:100%; object-fit:contain; margin:0; }
.attachment-thumb:hover, .attachment-thumb:focus-visible { outline:2px solid currentColor; }
[data-preview] { cursor:zoom-in; }
.attachment-thumb[data-preview="table"] { cursor:pointer; flex-direction:column; gap:5px; }
.attachment-thumb[data-preview="table"] span { font-size:12px; font-weight:400; }
button[data-preview] { display:block; padding:0; border:0; background:none; max-width:100%; margin:auto; }
.attachment-name { display:block; margin:7px 3px 3px; font-size:13px; line-height:1.35; }
.attachment-card details { padding:0; margin:6px 3px 1px; background:none; border:none; font-size:12px; }
.attachment-card summary { margin:0; padding:0; border:0; background:none; color:inherit; opacity:.78; }
.attachment-card details[open] { overflow-wrap:anywhere; }
.attachment-card:has(details[open]) { width:min(100%, 28rem); }
.attachment-wide { flex:1 1 100%; }
.attachment-heading { margin:12px 0 4px; font-size:14px; font-weight:600; }
#attachment-viewer {
  box-sizing:border-box; width:94vw; height:90vh; height:90dvh; padding:0; margin:auto;
  border:1px solid #52617a; border-radius:14px; background:#10151e; color:#eff5ff;
  font:14px system-ui; box-shadow:0 18px 72px #0009;
}
#attachment-viewer[open] { display:flex; flex-direction:column; }
#attachment-viewer::backdrop { background:#040910d9; }
html:has(#attachment-viewer[open]) { overflow:hidden; }
#attachment-viewer header { display:flex; flex-wrap:wrap; gap:6px; padding:10px; align-items:center; }
#attachment-title { flex:1 1 9rem; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
#attachment-viewer button, #attachment-viewer a {
  color:inherit; border:1px solid #52617a; background:#1b293f; padding:8px 12px;
  border-radius:8px; cursor:pointer; font:inherit; text-decoration:none;
}
#attachment-viewer button:hover, #attachment-viewer a:hover { background:#314561; }
#attachment-viewer .viewport {
  flex:1; overflow:auto; overscroll-behavior:contain; display:flex; background:#090d13;
  cursor:grab; touch-action:pan-x pan-y pinch-zoom;
}
#attachment-viewer .viewport:active { cursor:grabbing; }
#attachment-viewer img { flex:none; margin:auto; max-width:none; max-height:none; height:auto; user-select:none; }
#attachment-viewer [hidden] { display:none !important; }
#attachment-viewer .table-reader { flex:1; overflow:auto; overscroll-behavior:contain; }
.table-reader table {
  width:max-content; min-width:100%; margin:0; border-collapse:separate; border-spacing:0;
  font:13px/1.5 system-ui; font-variant-numeric:tabular-nums; color:#eff5ff;
}
.table-reader :is(th,td) {
  white-space:nowrap; text-align:left; padding:7px 12px; border:0;
  border-right:1px solid #304058; border-bottom:1px solid #304058;
}
.table-reader th { position:sticky; top:0; background:#243750; color:#d2e6ff; }
.table-reader tbody tr:nth-child(even) { background:#182334; }
.table-reader tbody tr:hover { background:#283e55; }
@media print {
  #attachment-viewer, #attachment-viewer::backdrop { display:none !important; }
  html:has(#attachment-viewer[open]) { overflow:visible; }
  .attachment-card { background:none; border-color:#aaa; }
  .attachment-name, .attachment-thumb { color:black; }
}
"""


def viewer_markup() -> str:
    return f"""<dialog id="attachment-viewer" aria-labelledby="attachment-title">
<header><strong id="attachment-title"></strong>
<a target="_blank" rel="noopener noreferrer">{escape(tr("Open PDF in new tab"))}</a>
<button type="button" aria-label="{escape(tr("Zoom out"))}">−</button>
<button type="button">{escape(tr("Fit"))}</button>
<button type="button" aria-label="{escape(tr("Zoom in"))}">+</button>
<button type="button" autofocus>{escape(tr("Close"))}</button></header>
<div class="viewport" tabindex="0"><img alt="" draggable="false"></div>
<div class="table-reader" tabindex="0" hidden></div>
</dialog>""" + SCRIPT

# Adapted from the site's diagram viewer. Native dialog handles focus trapping and Escape.
SCRIPT = """<script>
(() => {
  const dialog = document.getElementById('attachment-viewer');
  if (!dialog || !dialog.showModal) return;
  const viewport = dialog.querySelector('.viewport');
  const reader = dialog.querySelector('.table-reader');
  const image = viewport.querySelector('img');
  const title = dialog.querySelector('strong');
  const pdf = dialog.querySelector('a');
  const [minus, fit, plus, close] = dialog.querySelectorAll('button');
  let opener, fitWidth, drag;

  // Reuse a drawing or captured image already in the text, preserving any source link.
  for (const img of document.querySelectorAll('article .content img')) {
    if (img.closest('a,button')) continue;
    const local = [...img.closest('article').querySelectorAll('a[data-inline-image]')];
    if (!img.closest('.claude-drawing') && !local.some(a => a.href === img.src)) continue;
    const button = document.createElement('button');
    button.type = 'button';
    button.dataset.preview = 'image';
    img.replaceWith(button);
    button.append(img);
  }

  function reset() {
    if (!dialog.open || !image.naturalWidth) return;
    fitWidth = Math.min(viewport.clientWidth, viewport.clientHeight * image.naturalWidth / image.naturalHeight);
    image.style.width = Math.floor(fitWidth) + 'px';
    viewport.scrollTo(0, 0);
  }
  function zoom(factor) {
    if (!fitWidth || !image.width) return;
    const x = (viewport.clientWidth / 2 - image.offsetLeft + viewport.offsetLeft + viewport.scrollLeft) / image.width;
    const y = (viewport.clientHeight / 2 - image.offsetTop + viewport.offsetTop + viewport.scrollTop) / image.height;
    image.style.width = Math.min(fitWidth * 8, Math.max(fitWidth / 4, image.width * factor)) + 'px';
    viewport.scrollLeft = x * image.width - viewport.clientWidth / 2;
    viewport.scrollTop = y * image.height - viewport.clientHeight / 2;
  }
  image.onload = reset;
  window.addEventListener('resize', reset);
  minus.onclick = () => zoom(.8);
  plus.onclick = () => zoom(1.25);
  fit.onclick = reset;
  close.onclick = () => dialog.close();
  dialog.onkeydown = e => {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === '+' || e.key === '=') zoom(1.25);
    if (e.key === '-') zoom(.8);
    if (e.key === '0') reset();
  };
  dialog.onclick = e => {
    if (e.target === dialog || e.target === viewport) dialog.close();
  };
  dialog.onclose = () => {
    drag = null;
    reader.replaceChildren();
    image.removeAttribute('src');
    opener?.focus({preventScroll:true});
  };
  viewport.onpointerdown = e => {
    if (e.pointerType === 'touch' || e.button || e.target !== image) return;
    drag = {x:e.clientX, y:e.clientY, left:viewport.scrollLeft, top:viewport.scrollTop};
    image.setPointerCapture(e.pointerId);
  };
  image.onpointermove = e => {
    if (!drag) return;
    viewport.scrollLeft = drag.left + drag.x - e.clientX;
    viewport.scrollTop = drag.top + drag.y - e.clientY;
  };
  image.onlostpointercapture = () => { drag = null; };

  document.addEventListener('click', e => {
    if (e.defaultPrevented || e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    const link = e.target.closest('[data-preview]');
    if (!link) return;
    const isTable = link.dataset.preview === 'table';
    if (isTable) {
      const rows = JSON.parse(atob(link.dataset.rows));
      const table = document.createElement('table');
      const head = table.createTHead();
      const body = table.createTBody();
      const width = rows.reduce((n, row) => Math.max(n, row.length), 0);
      rows.forEach((row, i) => {
        const tr = (i ? body : head).insertRow();
        for (let j = 0; j < width; ++j) {
          const cell = document.createElement(i ? 'td' : 'th');
          cell.textContent = row[j] ?? '';
          tr.append(cell);
        }
      });
      reader.replaceChildren(table);
      title.textContent = link.nextElementSibling.textContent;
      table.setAttribute('aria-label', title.textContent);
    }
    const thumb = link?.querySelector('img');
    if (!isTable && !thumb?.naturalWidth) return;
    e.preventDefault();
    opener = link;
    reader.hidden = !isTable;
    viewport.hidden = minus.hidden = fit.hidden = plus.hidden = isTable;
    pdf.hidden = link.dataset.preview !== 'pdf';
    if (pdf.hidden) pdf.removeAttribute('href');
    else pdf.href = link.href;
    fitWidth = 0;
    image.style.width = 'auto';
    dialog.showModal();
    if (isTable) {
      reader.scrollTo(0, 0);
      reader.focus();
    } else {
      title.textContent = image.alt = thumb.alt;
      image.src = thumb.src;
    }
  });
})();
</script>"""
