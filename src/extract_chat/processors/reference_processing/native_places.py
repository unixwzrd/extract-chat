"""Read place cards and map points from captured ChatGPT widget metadata."""

from dataclasses import dataclass
import json
from math import cos, radians
import re
from urllib.parse import quote, urlsplit

from extract_chat.processors.reference_processing.reference_utils import escape_reference_text

_BUSINESS = r"turn\d{1,12}business\d{1,6}"
_ENTITY = re.compile(r'<Entity[ \t]+ref="(' + _BUSINESS + r')"\s+value=\{\1\.name\}[ \t]*/>')
_MAP = re.compile(r'<MapWidgetV2[ \t]+title="([^"\n]{1,280})"[ \t]+points=\{(\[[^\n]{1,8192}\])\}[ \t]*/>')
_PLACE_IMAGE = re.compile(r"https://images\.openai\.com/static-rsc-\d+/[A-Za-z0-9_-]+(?:\?purpose=preview)?")


def _ref(value: object) -> str | None:
    if not isinstance(value, dict) or value.get("ref_type") != "business":
        return None
    turn, index = value.get("turn_index"), value.get("ref_index")
    if type(turn) is int and type(index) is int and 0 <= turn < 10**12 and 0 <= index < 10**6:
        return f"turn{turn}business{index}"
    return None


def _coordinate(value: object, limit: int) -> float | None:
    if type(value) in {int, float} and -limit <= value <= limit:
        return float(value)
    return None


def _website(value: object) -> str:
    if not isinstance(value, str) or len(value) > 4096:
        return ""
    try:
        url = urlsplit(value)
        if url.scheme in {"https", "http"} and url.hostname and not (url.username or url.password):
            return quote(value, safe=":/?#@!$&'*+,;=%~")
    except ValueError:
        pass
    return ""


@dataclass(frozen=True)
class SavedPlace:
    name: str
    website: str
    image: str
    latitude: float | None
    longitude: float | None

    def link(self) -> str:
        label = escape_reference_text(self.name, html=False)
        return f"[{label}]({self.website})" if self.website else label


def _plot_places(places: list[SavedPlace | None]) -> str:
    """Build a north-up schematic without requesting or inventing map tiles."""
    points = [(i, place.latitude, place.longitude) for i, place in enumerate(places, start=1)
              if place is not None and place.latitude is not None and place.longitude is not None]
    if not points:
        return ""
    midpoint = sum(lat for _, lat, _ in points) / len(points)
    origin = points[0][2]
    longitudes = [((lon - origin + 180) % 360 - 180) * cos(radians(midpoint)) for _, _, lon in points]
    latitudes = [lat for _, lat, _ in points]
    left, right, top, bottom = min(longitudes), max(longitudes), max(latitudes), min(latitudes)
    scale = min(376 / max(right - left, 0.000001), 184 / max(top - bottom, 0.000001))
    dots = []
    for (number, lat, _), lon in zip(points, longitudes, strict=True):
        x, y = 220 + (lon - (left + right) / 2) * scale, 120 + ((top + bottom) / 2 - lat) * scale
        dots.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="10" fill="#3157a5"/>')
        dots.append(f'<text x="{x:.2f}" y="{y + 4:.2f}" fontSize="11" fontWeight="650" textAnchor="middle" fill="#ffffff">{number}</text>')
    return (
        '<box archived-coordinate-plot>\n'
        '<svg viewBox="0 0 440 240">\n'
        '<title>Saved map coordinates, north up</title>\n'
        '<rect x="1" y="1" width="438" height="238" rx="8" fill="none" stroke="#94a3b8" strokeOpacity=".4"/>\n'
        + "\n".join(dots) + '\n</svg>\n</box>'
    )


class SavedPlaces:
    """Exact ref-ID bindings, with no geocoding, lookup, or untrusted expression evaluation."""

    def __init__(self, references: list):
        self.places: dict[str, SavedPlace | None] = {}
        self.maps: set[tuple[str, tuple[str, ...]]] = set()
        for reference in references:
            if not isinstance(reference, dict) or reference.get("type") != "client_defined_widget" or reference.get("category") != "map":
                continue
            data = reference.get("data")
            points = data.get("points") if isinstance(data, dict) else None
            if not isinstance(points, list) or not 0 < len(points) <= 32:
                continue
            order = []
            for point in points:
                result = self._point(point)
                if result is None:
                    continue
                key, place = result
                order.append(key)
                if self.places.setdefault(key, place) != place:
                    self.places[key] = None
            title = data.get("title")
            refs = reference.get("refs")
            if isinstance(title, str) and len(title) <= 280 and isinstance(refs, list) and len(refs) == len(points):
                if tuple(order) == tuple(map(_ref, refs)):
                    self.maps.add((title, tuple(order)))

    @staticmethod
    def _point(point: object) -> tuple[str, SavedPlace] | None:
        if not isinstance(point, dict) or not isinstance(refs := point.get("refs"), list) or len(refs) != 1:
            return None
        key, name = _ref(refs[0]), point.get("name")
        if not key or not isinstance(name, str) or not name.strip() or len(name) > 280:
            return None
        entity = point.get("entity")
        entity = entity if isinstance(entity, dict) else {}
        thumbnails = entity.get("reconciled_thumbnails")
        preview_urls = {
            item["image_url"] for item in (thumbnails[:16] if isinstance(thumbnails, list) else [])
            if isinstance(item, dict) and item.get("obfuscated_provider") == "image-places"
            and isinstance(item.get("image_url"), str) and _PLACE_IMAGE.fullmatch(item["image_url"])
        }
        fallback = entity.get("image_url")
        image = next(iter(preview_urls)) if len(preview_urls) == 1 else (
            fallback if isinstance(fallback, str) and _PLACE_IMAGE.fullmatch(fallback) else ""
        )
        return key, SavedPlace(
            " ".join(name.split()), _website(entity.get("website_url")) or _website(entity.get("provider_url")),
            image, _coordinate(point.get("latitude"), 90), _coordinate(point.get("longitude"), 180),
        )

    def image(self, key: str) -> str:
        place = self.places.get(key)
        if not place or not place.image:
            return ""
        return f"![{escape_reference_text(place.name, html=False)}]({place.image})"

    def render_entities(self, text: str) -> str:
        return _ENTITY.sub(lambda match: place.link() if (place := self.places.get(match[1])) else "Place not in export", text)

    def render_maps(self, text: str) -> str:
        def replace(match: re.Match[str]) -> str:
            try:
                points = json.loads(match[2])
            except ValueError:
                return match[0]
            order = tuple(p.get("ref") if isinstance(p, dict) else None for p in points)
            if not all(isinstance(key, str) and re.fullmatch(_BUSINESS, key) for key in order):
                return match[0]
            title = escape_reference_text(match[1], html=False)
            if (match[1], order) not in self.maps:
                return f"**{title}:** No matching map points in the export."
            places = [self.places.get(key) for key in order]
            rows = [f"**{title}**", ""]
            if plot := _plot_places(places):
                rows.extend([plot, ""])
            rows.extend(["Saved map points (no basemap was included):", ""])
            for number, place in enumerate(places, start=1):
                if place is None:
                    rows.append(f"{number}. Place not in export")
                    continue
                coords = f" — {place.latitude:.5f}, {place.longitude:.5f}" if place.latitude is not None and place.longitude is not None else ""
                rows.append(f"{number}. {place.link()}{coords}")
            return "\n\n" + "\n".join(rows) + "\n\n"

        return _MAP.sub(replace, text)
