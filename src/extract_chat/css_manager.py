"""
CSS management for extract_chat_v2.

This module handles CSS generation and management for HTML output,
providing both default styles and custom CSS file support.
"""

import os
from pathlib import Path
from typing import Optional


def get_default_css_content() -> str:
    """Return the default CSS content for the HTML output."""
    return """html { scroll-padding-top: 22px; }
body {
    color: #e7ecf6;
    background-color: #10151e;
    font: 17px/1.6 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    max-width: 800px;
    margin: 0 auto;
    padding: 32px clamp(16px, 4vw, 38px);
    overflow-wrap: anywhere;
}

.title {
    color: #f0f6ff;
    font: 600 clamp(29px, 5vw, 42px)/1.18 Georgia, serif;
    letter-spacing: -0.025em;
    margin: .3em 0;
}
.reading-deck { color: #a5b4c8; font-size: 15px; }
.reading-model { color: #d6e6ff; font-size: 19px; font-weight: 600; }
.reading-model::before { content: "·"; padding: 0 .7em; color: #a5b4c8; font-weight: 400; }
.reading-nav { display: flex; gap: 8px; flex-wrap: wrap; margin: 1.2em 0; }
.reading-nav a {
    font-size: 14px; padding: 5px 13px; text-decoration: none; border-radius: 20px;
    color: #badaff; border: 1px solid #374b68;
}
.reading-nav a:hover, .reading-nav a:focus-visible { background: #203452; }
.conversation > h2 { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }

h2 {
    color: #d5e2ff;
    margin-top: 36px;
    font-size: 20pt;
}

h3 {
    color: #bed0ff;
    margin-top: 26px;
    font-size: 16pt;
}

p {
    margin: 0.6em 0;
}

.block > h3 {
    display: inline-block;
    margin: 0 10px .5em 0;
    font-size: 18px;
    color: #ffb88c;
    break-after: avoid;
}
.user-block > h3 { color: #a6cfff; }

.turn-model { color: #b7c7df; font-size: 14px; overflow-wrap: anywhere; }
.turn-metadata {
    color: #ccd8eb;
    font-size: 15px;
    line-height: 1.5;
    margin: 0 0 .75em;
    break-inside: avoid;
    break-after: avoid;
}
.turn-metadata code { user-select: all; -webkit-user-select: all; }

dl.activity-metadata {
    display: grid;
    grid-template-columns: max-content minmax(0, 1fr);
    gap: 3px 14px;
    margin: 8px 0 12px;
    font-size: 0.9em;
}

.activity-metadata dt { font-weight: 600; }
.activity-metadata dd { margin: 0; overflow-wrap: anywhere; }
.activity-metadata code { font-size: inherit; }
.export-limitation { font-size: 0.9em; color: #bdc8dc; }

pre {
    background-color: #1d2534;
    padding: 10px 14px;
    border-radius: 6px;
    border: 1px solid #2e3a52;
    overflow-x: auto;
    font-size: 10.5pt;
    margin: 0.75em 0;
    font-family: 'Fira Code', 'SFMono-Regular', Menlo, monospace;
    white-space: pre;
}

code {
    font-family: 'Fira Code', 'SFMono-Regular', Menlo, monospace;
    font-size: 10.5pt;
    background-color: #1d2534;
    padding: 2px 4px;
    border-radius: 4px;
}

ul, ol {
    margin: 8px 0;
    padding-left: 24px;
}

li {
    margin: 3px 0;
}

table {
    border-collapse: collapse;
    width: 100%;
    margin: 14px 0;
    background-color: #121a27;
    border: 1px solid #2b394f;
}

th, td {
    border: 1px solid #2b394f;
    padding: 10px;
    text-align: left;
}

th {
    background-color: #1b2538;
    color: #dee7ff;
}

.turn-index table { table-layout: fixed; font-size: 0.8em; margin: 8px 0 0; }
.turn-index th, .turn-index td { padding: 5px 8px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.turn-index th:first-child, .turn-index td:first-child { width: 25%; }
.turn-index th:nth-child(2), .turn-index td:nth-child(2) { width: 12%; }
.turn-index td a { display: block; overflow: hidden; text-overflow: ellipsis; }

tr:nth-child(even) {
    background-color: #151e2c;
}

.timestamp {
    color: #92a1c2;
    font-size: 10pt;
    margin: 6px 0;
}

details {
    overflow: auto;
    font-size: 14px;
    margin: 8px 0;
    padding: 10px 12px;
    background-color: #172134;
    border: 1px solid #253148;
    border-radius: 6px;
}

details > summary {
    cursor: pointer;
    color: #abc0ff;
    font-weight: 600;
    margin: -10px -12px;
    padding: 10px 12px;
    background-color: #142031;
    border-bottom: 1px solid #253148;
}

details[open] > summary {
    margin-bottom: 8px;
}
.claude-drawing { margin: 1em auto 1.7em; }
.claude-drawing img { border-radius: 12px; }
.artifact-list, .content { max-width: 100%; overflow-x: auto; }
.artifact-list audio { max-width: 100%; }
.turn-index table { min-width: 540px; }

/* Long prose must not squeeze the other columns down to individual letters. */
.content table, .table-wrapper table { overflow-wrap: normal; word-break: normal; }
.content :is(th, td), .table-wrapper :is(th, td) {
    vertical-align: top;
    min-width: 5ch;
    overflow-wrap: break-word;
}
.table-wrapper {
    margin: .65em 0;
    max-height: min(32rem, 65vh);
    overflow: auto;
    border: 1px solid #344760;
    border-radius: 9px;
    background: #121a27;
    font-size: 15px;
    line-height: 1.45;
}
.table-wrapper:focus-visible { outline: 2px solid #89bfff; outline-offset: -2px; }
.table-wrapper table { margin: 0; }
.table-wrapper th { position: sticky; top: 0; text-align: left; }
.table-wrapper td { white-space: pre-wrap; }
.table-wrapper .prose-cell { min-width: min(32ch, 65vw); max-width: 60ch; }
.table-wrapper .time-cell { white-space: nowrap; font-variant-numeric: tabular-nums; }
.table-sample { color: #bccae0; font-size: 14px; margin: .25em 0; }

.exported-widget {
    margin: 1em 0;
    padding: 12px;
    border: 1px solid #2e3a52;
    border-radius: 6px;
}
.exported-widget svg { display: block; margin: 0 auto; }
.content p:has(> a > .image-search-thumbnail) {
    display: grid;
    grid-auto-flow: column;
    grid-auto-columns: max(142px, calc((100% - 1em) / 3));
    gap: 0.5em;
    overflow-x: auto;
    scroll-snap-type: x proximity;
}
.content p:has(> a > .image-search-thumbnail) > a { scroll-snap-align: start; }
.content .image-search-thumbnail { display: block; width: 100%; aspect-ratio: 5 / 4; object-fit: cover; border-radius: 8px; }
.widget-box, .widget-row { display: grid; gap: 0.4em; }
.widget-row { padding-left: 0.75em; border-left: 2px solid #2e3a52; }
.widget-thumbnail { display: block; max-width: 100%; height: auto; aspect-ratio: 4 / 3; object-fit: cover; border-radius: 6px; }
.widget-row:has(> div:first-child .widget-thumbnail) {
    grid-template-columns: min(116px, 30%) minmax(0, 1fr);
    align-items: start;
    gap: 0.75em;
}
.widget-grid {
    --widget-columns: 12;
    display: grid;
    gap: 0.5em;
    grid-template-columns: repeat(auto-fit, minmax(min(9em, 100%), 1fr));
    grid-template-columns: repeat(auto-fit, minmax(min(100%, max(9em, calc((100% + 0.5em) / var(--widget-columns, 12) - 0.5em))), 1fr));
}
.widget-grid-item { padding: 0.5em; background: #172134; border-radius: 4px; }
.widget-centered { text-align: center; }
.widget-row.widget-centered { padding-left: 0; border-left: 0; }
.widget-bordered, .widget-surface { border-radius: 6px; padding: 0.6em; }
.widget-bordered { border: 1px solid #3d4b68; }
.widget-surface { background: #142031; }
.widget-arrow { color: #bdc8dc; }
.widget-caption { font-size: 0.9em; color: #bdc8dc; }
.widget-title { font-weight: 650; font-size: 1.25em; }
.widget-status { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5em; margin: 0.6em 0; }
.widget-badge { display: inline-block; border: 1px solid currentColor; border-radius: 99px; padding: 0 0.6em; font-size: 0.85em; }
.widget-color-success { color: #4ade80; }
.widget-color-warning { color: #fcd34d; }
.widget-color-danger { color: #fda4af; }
.widget-color-secondary { color: #bdc8dc; }
.widget-tabular { font-variant-numeric: tabular-nums; }
.widget-small { font-size: 0.85em; }
.exported-chart { background: #17202b; padding: 1em; border-radius: 12px; margin: 1em 0 1.7em; }
.exported-chart figcaption { margin-bottom: 0.45em; }
.chart-legend { display: flex; gap: 0.35em 1em; flex-wrap: wrap; font-size: 0.9em; }
.quadratic-preview {
    display: grid;
    grid-template-columns: minmax(12em, 2fr) minmax(0, 3fr);
    align-items: center;
    margin: 0 0 1em;
    background: #17202b;
    border: 1px solid #354258;
    border-radius: 12px;
}
.quadratic-panel { align-self: stretch; padding: 0.85em; border-right: 1px solid #354258; }
.quadratic-formula { font-size: 1.25em; text-align: center; }
.quadratic-summary { min-height: 2.8em; text-align: center; font-variant-numeric: tabular-nums; }
.quadratic-controls:not([hidden]) { display: grid; gap: 0.4em; }
.quadratic-controls label {
    display: grid;
    grid-template-columns: 1em 3.5em minmax(0, 1fr);
    align-items: center;
    column-gap: 0.35em;
}
.quadratic-controls output { text-align: right; font-size: 0.85em; font-variant-numeric: tabular-nums; }
.quadratic-controls input { width: 100%; min-width: 0; margin: 0; accent-color: #5ca9ff; color-scheme: dark; }
.quadratic-controls button {
    justify-self: end; cursor: pointer; background: #263b55; border: 1px solid #4a6282;
    color: white; border-radius: 6px; padding: .35em 1em; font: inherit; font-size: 14px;
}
.quadratic-preview svg { width: 100%; }
@media (max-width: 680px) {
    .quadratic-preview { grid-template-columns: minmax(0, 1fr); }
    .quadratic-panel { border-right: 0; border-bottom: 1px solid #354258; }
}
.writing-card {
    margin: 1em 0;
    padding: 0.9em 1.1em;
    border: 1px solid #3d4b68;
    border-radius: 10px;
    background: #1c2638;
}
.writing-card > header { color: #bdc8dc; font-size: 0.9em; padding-bottom: 0.5em; border-bottom: 1px solid #3d4b68; }
.display-math { margin: 0.8em 0; overflow-x: auto; }
.display-math > code { display: block; white-space: pre; }

.tool-message {
    background-color: #1d1d2b;
    border: 1px solid #493f6b;
    padding: 14px;
    margin: 12px 0;
    border-radius: 6px;
}

.error-message {
    background-color: #261a1f;
    border: 1px solid #a15b5b;
    padding: 14px;
    margin: 12px 0;
    border-radius: 6px;
}

.block {
    margin: 1.7em 0;
    border-radius: 15px;
}

.user-block {
    background-color: #1b293d;
    padding: 1em 1.25em;
}

.tool-block, .system-block { padding: 1em; }

.tool-block {
    border-left-color: #f4a261;
    background-color: #2d2116;
    margin-left: 24px;
}

.system-block {
    border-left-color: #ff6b6b;
    background-color: #32161b;
}

.block-header {
    font-weight: 600;
    margin-bottom: 12px;
    color: #e0e8ff;
}

.content {
    white-space: normal;
    word-wrap: break-word;
}

.content > :first-child { margin-top: 0; }
.content > :last-child { margin-bottom: 0; }
.content p { white-space: pre-line; }

.code-block {
    background: #0e131f;
    color: #f2f2f2;
    padding: 18px;
    border-radius: 6px;
    overflow-x: auto;
    font-family: 'Fira Code', 'SFMono-Regular', Menlo, monospace;
    margin: 14px 0;
    white-space: pre;
}

.tool-call {
    background: #152032;
    border: 1px solid #263246;
    border-radius: 6px;
    padding: 12px;
}

.references {
    margin-top: 8px;
}

.references li {
    margin-bottom: 8px;
}

.references li .excerpt {
    display: block;
    margin-top: 4px;
    color: #c7d2ef;
    font-style: italic;
}

.references li .lines {
    margin-left: 6px;
    color: #9baed7;
}

.references li .backref {
    margin-left: 6px;
    text-decoration: none;
    color: #8fbaff;
}

.references li .backref:hover, sup a:hover {
    text-decoration: underline;
}

sup[id^="ref-source-"], .references [id^="ref-target-"] {
    scroll-margin-top: 4rem;
}

sup[id^="ref-source-"]:target, .references li:has(> a:target) {
    background: rgba(95, 169, 255, 0.18);
    outline: 2px solid #78b5fb;
    outline-offset: 3px;
    border-radius: 3px;
}

sup a {
    color: #8fbaff;
    text-decoration: none;
}

a {
    color: #6aa7ff;
    overflow-wrap: anywhere;
}

a:hover {
    color: #3d7ce6;
}

.block + .references {
    margin-top: 24px;
}

.tool-input, .tool-output {
    background: #1c2638;
    padding: 10px;
    border-radius: 6px;
    margin: 6px 0;
    border: 1px solid #2d3b52;
}

@media (max-width: 768px) {
    body {
        padding: 16px;
        font-size: 16px;
    }
    
    .user-block { padding: 1em; }
    .reading-model { display: block; }
    .reading-model::before { content: none; }
    .exported-chart { padding: .75em; }
    
    .code-block {
        padding: 14px;
        font-size: 12px;
    }
}

@media print {
    .chart-interactive { display: none; }
    .exported-chart > svg { display: block !important; }
    .exported-chart > .chart-legend { display: flex !important; }
    .reading-nav { display: none; }
    .title, .reading-deck, .reading-model, .block > h3, .turn-model, .turn-metadata { color: black; }
    .turn-metadata code { background: none; }
    .content, .artifact-list, details { overflow: visible; }
    .table-wrapper { max-height: none; overflow: visible !important; font-size: 10pt; }
    .table-wrapper, .table-wrapper *, .table-sample { color: black !important; background: none !important; }
    .table-wrapper th { position: static; }
    .table-wrapper tr { break-inside: avoid; }
    .table-wrapper :is(th, td), .content :is(th, td) {
        min-width: 0;
        padding: 4px;
        overflow-wrap: anywhere;
    }
    .table-wrapper .time-cell { white-space: normal; }
    .attachment-strip:has(.table-wrapper) { display: block; }
    .block:has(.table-wrapper) { break-inside: auto; page-break-inside: auto; }
    body {
        background: white;
        color: black;
        max-width: none;
        padding: 0;
    }
    
    .block {
        break-inside: avoid;
        page-break-inside: avoid;
        box-shadow: none;
        border-left-color: #666;
        background-color: #fff;
    }
}
"""


def get_css_content(css_file_path: Optional[str] = None) -> str:
    """Get CSS content from file or return default."""
    if css_file_path and os.path.exists(css_file_path):
        try:
            with open(css_file_path, 'r', encoding='utf-8') as f:
                return f.read()
        except Exception as e:
            print(f"Warning: Could not read CSS file {css_file_path}: {e}")
    return get_default_css_content()


def write_css_file(output_path: str, css_content: Optional[str] = None) -> str:
    """Write CSS content to a file."""
    if css_content is None:
        css_content = get_default_css_content()
    css_path = get_css_file_path(output_path)
    try:
        with open(css_path, 'w', encoding='utf-8') as f:
            f.write(css_content)
        return css_path
    except Exception as e:
        print(f"Warning: Could not write CSS file {css_path}: {e}")
        return ""


def get_css_file_path(html_file_path: str) -> str:
    """Get the CSS file path for a given HTML file."""
    html_path = Path(html_file_path)
    css_path = html_path.with_suffix('.css')
    return str(css_path)


def create_external_css_link(css_file_path: str) -> str:
    """Create an HTML link tag for external CSS."""
    return f'<link rel="stylesheet" type="text/css" href="{css_file_path}">'


def create_inline_css_style(css_content: str) -> str:
    """Create an HTML style tag with inline CSS."""
    return f'<style>\n{css_content}\n</style>'
