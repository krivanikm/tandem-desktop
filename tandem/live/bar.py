import json
import sys

from tandem import config, state

COLORS = {
    "run": "#4a9eff",
    "pause": "#e6b800",
    "stop": "#e05a5a",
}


def render(st) -> str:
    mode = st.mode
    if mode == "idle":
        return ""
    if mode == "run":
        name = st.backend or "terra"
        parts = ["\u25b6 " + name, f"krok {st.step}"]
        if st.app:
            parts.append(st.app)
        return " \u00b7 ".join(parts)
    if mode == "pause":
        reason = st.reason or "pauza"
        return f"\u23f8 pauza: {reason}"
    if mode == "stop":
        return "\u25a0 stop"
    return ""


def _block(st):
    text = render(st)
    if not text:
        return None
    block = {"name": "tandem", "full_text": text}
    color = COLORS.get(st.mode)
    if color:
        block["color"] = color
    return block


def _prepend(line, st):
    block = _block(st)
    if block is None:
        return line
    raw = line
    s = raw.rstrip("\n")
    prefix = ""
    if s.startswith(","):
        prefix = ","
        s = s[1:]
    s_stripped = s.lstrip()
    suffix = ""
    if s_stripped.endswith(","):
        suffix = ","
        s_stripped = s_stripped[:-1]
    try:
        items = json.loads(s_stripped)
    except Exception:
        return line
    if not isinstance(items, list):
        return line
    items = [block] + items
    out = prefix + json.dumps(items, ensure_ascii=False) + suffix
    if raw.endswith("\n"):
        out += "\n"
    return out


def _run_wrap(cfg):
    for line in sys.stdin:
        st = state.load(cfg)
        sys.stdout.write(_prepend(line, st))
        sys.stdout.flush()


def main(argv: list[str]) -> int:
    cfg = config.load()
    if "--i3status-wrap" in argv:
        _run_wrap(cfg)
        return 0
    st = state.load(cfg)
    line = render(st)
    if line:
        print(line)
    return 0
