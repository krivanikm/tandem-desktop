import base64
import json
import math

from mcp import types

from tandem import imaging
from tandem.guard import Context, Guard, Window


def json_text(value) -> types.TextContent:
    return types.TextContent(text=json.dumps(value, ensure_ascii=False))


def text_of(content) -> str:
    return "\n".join(item.text for item in content if isinstance(item, types.TextContent))


def payload(result: types.CallToolResult):
    if result.structured_content is not None:
        return result.structured_content
    for item in result.content:
        if isinstance(item, types.TextContent):
            try:
                return json.loads(item.text)
            except ValueError:
                continue
    return None


def filter_windows(data, guard: Guard, ctx: Context, window_data=None):
    hidden = {str(w.id) for w in ctx.windows if guard.is_hidden(w)}
    classes = {w.wm_class.casefold() for w in ctx.windows if str(w.id) in hidden and w.wm_class}

    def private(item):
        if not isinstance(item, dict):
            return True
        if str(item.get("window_id", item.get("id"))) in hidden or item.get("hidden") is True:
            return True
        title = item.get("title") or item.get("window_title") or item.get("name") or ""
        for key in ("wm_class", "app_id", "name", "command", "app_name_or_bundle_identifier"):
            name = item.get(key) or ""
            if key == "name" and name.casefold() in classes:
                return True
            if guard.is_hidden(Window(0, name, title, (0, 0, 0, 0))):
                return True
        return False

    hidden_pids = {
        str(item["pid"]) for item in objects([window_data, data])
        if item.get("pid") is not None and private(item)
    }

    def allowed(item):
        return not private(item) and str(item.get("pid")) not in hidden_pids

    def filtered(items):
        return [item for item in items if allowed(item)] if isinstance(items, list) else []

    if isinstance(data, list):
        return filtered(data)
    if not isinstance(data, dict):
        return None
    result = dict(data)
    for key in ("apps", "accessible_apps", "windows"):
        if key in data:
            result[key] = filtered(data[key])
    for key in ("focused_window", "window"):
        if key in data:
            result[key] = data[key] if allowed(data[key]) else None
    return result if allowed(result) else None


def objects(data):
    if isinstance(data, dict):
        yield data
        for child in data.values():
            yield from objects(child)
    elif isinstance(data, list):
        for child in data:
            yield from objects(child)


def elements(data) -> dict[int, dict]:
    found = {}
    for node in objects(data):
        index = node.get("element_index", node.get("index"))
        if index is None or not ("role" in node or "name" in node):
            continue
        try:
            index = int(index)
        except (ValueError, TypeError):
            continue
        found[index] = {"role": node.get("role") or "", "name": node.get("name") or ""}
    return found


def _origin(meta, target, windows):
    if not meta.get("cropped_to_window"):
        return meta.get("monitor_x", 0), meta.get("monitor_y", 0)
    title = meta.get("window_title")
    if target is not None:
        target = next((w for w in windows if w.id == target.id), target)
    if title and (target is None or target.title != title):
        matches = [w for w in windows if w.title == title]
        target = matches[0] if len(matches) == 1 else None
    if target is None:
        raise ValueError("Neznáma poloha výrezu snímky.")
    return target.bounds[:2]


def mask_images(result, data, rects, target, windows) -> bytes | None:
    images = [item for item in result.content if isinstance(item, types.ImageContent)]
    if not images:
        return None
    captions = [obj for obj in objects(data) if "coordinate_width" in obj or "scale" in obj]
    if len(captions) < len(images):
        if rects:
            raise ValueError("Chýbajú metadáta pre maskovanie snímky.")
        captions = [{} for _ in images]
    changed = False
    for image, meta in zip(images, captions[-len(images):]):
        png = base64.b64decode(image.data)
        if rects or image.mime_type != "image/png":
            origin = _origin(meta, target, windows) if rects else (0, 0)
            scale = meta.get("scale")
            if scale is None:
                scale = meta["width"] / meta["coordinate_width"] if rects else 1.0
            if not math.isfinite(scale) or scale <= 0:
                raise ValueError("Neplatná mierka snímky.")
            png = imaging.mask_png(png, rects, origin, scale)
            image.data = base64.b64encode(png).decode()
            image.mime_type = "image/png"
            for key, value in (("format", "png"), ("mime_type", "image/png"), ("bytes", len(png)), ("quality", None)):
                if key in meta and meta[key] != value:
                    meta[key] = value
                    changed = True
    if changed:
        result.content = [*images, json_text(data)]
    return png
