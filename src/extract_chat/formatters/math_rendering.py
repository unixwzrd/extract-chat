"""Convert delimited transcript math to inert, offline MathML."""

from functools import lru_cache
from html import escape
import re
from xml.etree.ElementTree import tostring

from latex2mathml.converter import convert_to_element
from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock
from markdown_it.rules_inline import StateInline

_MAX_TEX = 4096
_INLINE_MARK = re.compile(r"\\(?:\\|[()])")
_NUMERIC_REF = re.compile(r"&#x([0-9a-fA-F]{1,6});")
_ACTIVE_COMMAND = re.compile(r"\\(?:href|url|style|class|html\w*|includegraphics|input|include|def|gdef|edef|xdef|newcommand|renewcommand|let)(?![a-zA-Z])")
_TAGS = set(
    "math mi mn mo mtext mspace mrow mfrac msqrt mroot mstyle mphantom mpadded "
    "msub msup msubsup munder mover munderover mmultiscripts mprescripts none "
    "mtable mtr mtd menclose merror".split()
)
_ATTRIBUTES = set(
    "display xmlns displaystyle scriptlevel mathvariant mathsize stretchy symmetric "
    "fence separator form movablelimits maxsize minsize lspace rspace accent accentunder "
    "linethickness width height depth voffset notation columnalign rowalign "
    "columnspacing rowspacing columnlines rowlines columnspan rowspan".split()
)


@lru_cache(maxsize=128)
def _render_tex(tex: str, display: str) -> str | None:
    if _ACTIVE_COMMAND.search(tex):
        return None
    try:
        tree = convert_to_element(tex, display=display)
        for node in tree.iter():
            if node.tag not in _TAGS or node.attrib.keys() - _ATTRIBUTES:
                return None
            if node.text:
                if node.tag == "mi" and node.text.startswith("\\"):
                    return None  # Unknown TeX command; keep the whole formula.
                # The converter stores its Unicode symbols as numeric entities.
                # Decode them *as text*, then let the XML serializer escape it.
                node.text = _NUMERIC_REF.sub(lambda match: chr(int(match[1], 16)), node.text)
        return tostring(tree, encoding="us-ascii").decode("ascii")
    except Exception:  # A malformed equation must not abort an otherwise valid export.
        return None


def _inline_math(state: StateInline, silent: bool) -> bool:
    start = state.pos
    if not state.src.startswith(r"\(", start):
        return False
    limit = min(state.posMax, start + _MAX_TEX + 4)
    newline = state.src.find("\n", start + 2, limit)
    if newline != -1:
        limit = newline
    for match in _INLINE_MARK.finditer(state.src, start + 2, limit):
        if match[0] == r"\\":
            continue
        tex = state.src[start + 2:match.start()]
        if match[0] != r"\)" or not tex.strip():
            return False
        if not silent:
            token = state.push("transcript_math_inline", "", 0)
            token.content = tex
            token.meta["source"] = state.src[start:match.end()]
        state.pos = match.end()
        return True
    return False


def _display_math(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    if state.sCount[start] - state.blkIndent >= 4:
        return False
    begin = state.bMarks[start] + state.tShift[start]
    opening = state.src[begin:begin + 2]
    closing = {r"\[": r"\]", "$$": "$$"}.get(opening)
    if not closing:
        return False
    for line in range(start, min(end, start + 64)):
        if state.eMarks[line] - begin > _MAX_TEX or (line > start and (
            state.isEmpty(line) or state.sCount[line] < state.blkIndent
        )):
            return False
        first = begin + 2 if line == start else state.bMarks[line] + state.tShift[line]
        current = state.src[first:state.eMarks[line]].rstrip()
        if not current.endswith(closing):
            continue
        source = state.getLines(start, line + 1, state.blkIndent, False).strip()
        tex = source[2:-2]
        if not tex.strip():
            return False
        if not silent:
            token = state.push("transcript_math_block", "", 0)
            token.content = tex
            token.meta["source"] = source
            token.map = [start, line + 1]
            state.line = line + 1
        return True
    return False


def use_math_rendering(markdown: MarkdownIt) -> MarkdownIt:
    markdown.inline.ruler.before("escape", "transcript_math_inline", _inline_math)
    markdown.block.ruler.before("html_block", "transcript_math_block", _display_math, {"alt": ["paragraph"]})

    def render(tokens, index, options, env):
        token = tokens[index]
        display = "block" if token.type == "transcript_math_block" else "inline"
        rendered = _render_tex(token.content.strip(), display)
        if rendered is None:
            source = escape(token.meta["source"]).encode("ascii", "xmlcharrefreplace").decode("ascii")
            rendered = f"<code>{source}</code>"
        return f'<div class="display-math">{rendered}</div>' + "\n" if display == "block" else rendered

    markdown.renderer.rules["transcript_math_inline"] = render
    markdown.renderer.rules["transcript_math_block"] = render
    return markdown
