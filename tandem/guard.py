import re
from dataclasses import dataclass, field


@dataclass
class Window:
    id: int
    wm_class: str
    title: str
    bounds: tuple[int, int, int, int]
    visible: bool = True
    focused: bool = False
    workspace: str | None = None


@dataclass
class Context:
    windows: list[Window]
    elements: dict[tuple[int, str], dict[int, dict]] = field(default_factory=dict)
    pending_text: dict[int, str] = field(default_factory=dict)

    @property
    def snapshot(self) -> tuple[int, str] | None:
        if len(self.elements) == 1:
            key = next(iter(self.elements))
            if isinstance(key, tuple) and len(key) == 2 and isinstance(key[1], str) and key[1]:
                return key
        return None


@dataclass
class Decision:
    action: str
    reason: str = ""
    category: str | None = None
    mask: list[tuple[int, int, int, int]] = field(default_factory=list)
    target: Window | None = None


READONLY_TOOLS: set[str] = {
    "screenshot",
    "list_windows",
    "focused_window",
    "list_apps",
    "get_app_state",
    "get_tree_page",
    "i3_workspaces",
}

MUTATING_TOOLS: set[str] = {
    "click",
    "drag",
    "scroll",
    "press_key",
    "type_text",
    "perform_action",
    "set_value",
    "activate_window",
    "move_window",
    "resize_window",
    "i3_move_to_workspace",
    "i3_layout",
    "annotate",
}


WINDOW_SELECTORS = (
    "window_id", "app_id", "wm_class", "title", "window_title", "app_name_or_bundle_identifier",
)
POINTS = (("x", "y"), ("start_x", "start_y"), ("end_x", "end_y"), ("x2", "y2"))
WINDOW = {"window_id", "wm_class", "app_id", "title"}
POINTER_WINDOW = WINDOW - {"title"} | {"window_title"}
ELEMENT = {"element_index", "snapshot_id"}
CAPTURE = {"scale", "max_width", "max_height", "max_bytes", "format", "quality"}
TREE = {"tree_detail", "interactive_only"}
AFTER = CAPTURE | {"include_tree", "max_tree_bytes", "tree_detail", "screenshot_after"}
TOOL_ARGS = {
    "list_apps": set(),
    "list_windows": set(),
    "focused_window": set(),
    "screenshot": WINDOW | CAPTURE | {"full_screen", "raise_window"},
    "get_app_state": WINDOW | CAPTURE | TREE | {
        "app_name_or_bundle_identifier", "include_screenshot", "max_depth", "max_nodes",
        "max_tree_bytes", "verbose",
    },
    "get_tree_page": TREE | {"snapshot_id", "offset", "query", "role", "within"},
    "activate_window": WINDOW | AFTER,
    "type_text": WINDOW | ELEMENT | AFTER | {"delivery", "text", "paste_fallback"},
    "press_key": WINDOW | ELEMENT | AFTER | {"delivery", "key"},
    "click": POINTER_WINDOW | ELEMENT | AFTER | {
        "button", "click_count", "delivery", "x", "y", "relative", "coordinate_space",
    },
    "scroll": POINTER_WINDOW | ELEMENT | AFTER | {"delivery", "direction", "pages", "x", "y", "relative"},
    "drag": POINTER_WINDOW | AFTER | {"delivery", "start_x", "start_y", "end_x", "end_y"},
    "set_value": POINTER_WINDOW | ELEMENT | AFTER | {"value"},
    "perform_action": POINTER_WINDOW | ELEMENT | AFTER | {"action"},
    "move_window": WINDOW | AFTER | {"x", "y"},
    "resize_window": WINDOW | AFTER | {"width", "height"},
    "annotate": {"id", "shape", "x", "y", "x2", "y2", "w", "h", "color", "ttl_ms", "text"},
    "i3_workspaces": set(),
    "i3_layout": {"window_id", "op"},
    "i3_move_to_workspace": {"window_id", "workspace"},
}


class Guard:
    def __init__(self, guard_cfg: dict):
        self._denied_tools = set(guard_cfg.get("denied_tools", ()))
        self._hidden_wm_classes = tuple(
            name.casefold() for name in guard_cfg.get("hidden_wm_classes", ())
        )
        self._hidden_title_patterns = self._compile(guard_cfg.get("hidden_title_patterns", ()))
        self._blocked_title_patterns = self._compile(guard_cfg.get("blocked_title_patterns", ()))
        sensitive = guard_cfg.get("sensitive_patterns", {})
        self._sensitive_patterns = {
            category: self._compile(sensitive.get(category, ()))
            for category in ("send", "pay", "delete", "auth", "system")
        }

    @staticmethod
    def _compile(patterns) -> tuple[re.Pattern[str], ...]:
        return tuple(re.compile(pattern, re.I) for pattern in patterns)

    def _is_hidden_class(self, wm_class: str) -> bool:
        folded = wm_class.casefold()
        return any(name in folded for name in self._hidden_wm_classes)

    def is_hidden(self, w: Window) -> bool:
        return self._is_hidden_class(w.wm_class) or any(
            pattern.search(w.title) for pattern in self._hidden_title_patterns
        )

    @staticmethod
    def _index(value: object) -> int | None:
        if type(value) is int:
            return value
        if isinstance(value, str):
            try:
                return int(value)
            except ValueError:
                return None
        return None

    @staticmethod
    def _key_parts(key: str) -> list[str]:
        if len(key) == 1 and key.isprintable():
            return [key]
        return [part.replace("-", "").replace(" ", "") for part in key.split("+")]

    @staticmethod
    def _is_enter(tool: str, args: dict) -> bool:
        key = args.get("key")
        return (
            tool == "press_key"
            and isinstance(key, str)
            and Guard._key_parts(key)[-1].strip().casefold() in {"return", "kp_enter", "enter"}
        )

    @staticmethod
    def _window_at(x: float, y: float, ctx: Context) -> Window | None:
        for w in ctx.windows:
            left, top, width, height = w.bounds
            if w.visible and left <= x < left + width and top <= y < top + height:
                return w
        return None

    def _matches(self, key, value, windows):
        if key == "window_id":
            wid = self._index(value)
            return [w for w in windows if w.id == wid]
        if not isinstance(value, str) or not value.strip():
            return []
        query = value.casefold()
        if key in ("title", "window_title"):
            return [w for w in windows if query in w.title.casefold()]
        if key == "app_id":
            query = query.removesuffix(".desktop")
            return [
                w for w in windows
                if w.wm_class.casefold().removesuffix(".desktop").split(".")[-1] == query
                or w.wm_class.casefold().removesuffix(".desktop") == query
            ]
        return [w for w in windows if w.wm_class.casefold() == query]

    def _selectors(self, args, ctx):
        for key in WINDOW_SELECTORS:
            if args.get(key) is not None:
                yield key, self._matches(key, args[key], ctx.windows)

    def target(self, tool: str, args: dict, ctx: Context) -> Window | None:
        return self._target(tool, args, ctx, list(self._selectors(args, ctx)))

    def _target(self, tool, args, ctx, selectors):
        if selectors:
            return next(iter(selectors[0][1]), None)
        if tool in {"click", "scroll", "drag", "annotate"}:
            for x, y in POINTS:
                if type(args.get(x)) is int and type(args.get(y)) is int:
                    return self._window_at(args[x], args[y], ctx)
        return next((w for w in ctx.windows if w.focused), None)

    def check(self, tool: str, args: dict, ctx: Context) -> Decision:
        if not isinstance(tool, str) or tool in self._denied_tools or (
            tool not in READONLY_TOOLS and tool not in MUTATING_TOOLS and tool != "run_batch"
        ):
            return Decision("deny", "Nástroj je zakázaný alebo neznámy.", "tool")
        if not isinstance(args, dict):
            return Decision("deny", "Neplatné argumenty nástroja.", "tool")
        if tool == "run_batch":
            return self._check_batch(args)

        selectors = list(self._selectors(args, ctx))
        target = self._target(tool, args, ctx, selectors)
        denied = self._check_targets(tool, args, ctx, selectors, target)
        if denied:
            return denied

        element = {}
        index = args.get("within" if tool == "get_tree_page" else "element_index")
        snapshot = args.get("snapshot_id")
        if index is not None or snapshot is not None or tool == "get_tree_page":
            key = ctx.snapshot
            if (
                not key or not target or key[0] != target.id
                or (snapshot is not None and snapshot != key[1])
                or any(w.id != target.id for _, matches in selectors for w in matches)
                or (index is not None and self._index(index) not in ctx.elements[key])
            ):
                return Decision("deny", "Neznámy element alebo snapshot, najprv get_app_state.", "tool", target=target)
            if index is not None:
                element = ctx.elements[key][self._index(index)]

        decision = Decision("allow", target=target)
        if tool in MUTATING_TOOLS and tool != "annotate":
            decision = self._check_sensitive(tool, args, ctx, target, element)
        if tool in READONLY_TOOLS or args.get("screenshot_after"):
            decision.mask = [w.bounds for w in ctx.windows if w.visible and self.is_hidden(w)]
        return decision

    def _check_targets(self, tool, args, ctx, selectors, target):
        if args.get("coordinate_space") not in (None, "desktop", "screen"):
            return Decision("deny", "coordinate_space musí byť desktop alebo screen.", "tool", target=target)
        if args.get("relative"):
            return Decision("deny", "Relatívne súradnice (relative) nemožno overiť.", "tool", target=target)
        scale = args.get("scale")
        if scale is not None and (isinstance(scale, bool) or not isinstance(scale, (int, float)) or not 0 < scale <= 1):
            return Decision("deny", "Mierka scale musí byť v rozsahu (0, 1].", "tool", target=target)

        for key, value in args.items():
            if value is not None and key not in TOOL_ARGS[tool] and key not in ("intent", "approval_id"):
                return Decision("deny", f"Argument {key} nemožno overiť.", "hidden", target=target)
        if (tool == "get_app_state" or args.get("include_tree")) and target is None:
            return Decision("deny", "Cieľ stromu nemožno overiť.", "hidden")
        targets = []
        for key, matches in selectors:
            if not matches:
                return Decision("deny", f"Cieľ podľa {key} nemožno overiť.", "hidden", target=target)
            targets.extend(matches)
        uses_focus = tool not in {"list_windows", "list_apps", "i3_workspaces"} and not (
            tool == "screenshot" and args.get("full_screen") is True
        )
        if not selectors and target and uses_focus:
            targets.append(target)

        has_point = False
        for x, y in POINTS:
            required = tool == "drag" and x in ("start_x", "end_x")
            if not required and args.get(x) is None and args.get(y) is None:
                continue
            if type(args.get(x)) is not int or type(args.get(y)) is not int:
                return Decision("deny", f"Neplatný bod {x}, {y}.", "tool", target=target)
            has_point = True
            window = self._window_at(args[x], args[y], ctx)
            if window:
                targets.append(window)
        if tool in MUTATING_TOOLS and target is None and not has_point:
            return Decision("deny", "Cieľové okno nemožno overiť.", "hidden")
        if tool == "scroll" and args.get("x") is None and args.get("element_index") is None:
            if not selectors:
                return Decision("deny", "Polohu ukazovateľa nemožno overiť.", "hidden", target=target)
            for w in list(targets):
                x, y, width, height = w.bounds
                window = self._window_at(x + width // 2, y + height // 2, ctx)
                if window:
                    targets.append(window)

        if tool in MUTATING_TOOLS and tool != "annotate" and args.get("delivery") != "background":
            focused = next((w for w in ctx.windows if w.focused), None)
            if focused is not None and focused not in targets:
                targets.append(focused)

        for w in targets:
            if self.is_hidden(w):
                return Decision("deny", "Cieľ je skrytý.", "hidden", target=w)
        if (tool == "get_app_state" or args.get("include_tree")) and any(
            w.id != target.id for _, matches in selectors for w in matches
        ):
            return Decision("deny", "Nejednoznačný cieľ stromu, použi window_id.", "hidden", target=target)
        if tool in MUTATING_TOOLS and tool != "annotate":
            for w in targets:
                if any(pattern.search(w.title) for pattern in self._blocked_title_patterns):
                    return Decision("deny", "Cieľ je zakázaná sociálna sieť.", "social", target=w)

        return None

    def _check_sensitive(self, tool, args, ctx, target, element):
        texts = [args.get(field) for field in ("intent", "text", "value", "action")]
        texts.append(element.get("name"))
        if target is not None:
            pending = ctx.pending_text.get(target.id, "")
            if self._is_enter(tool, args):
                texts.append(pending)
            elif tool == "type_text" and isinstance(args.get("text"), str):
                combined = pending + args["text"]
                texts.append(combined)
                texts.extend(re.split(r"[\r\n]", combined))

        role = element.get("role")
        if isinstance(role, str) and "password" in role.casefold():
            return Decision("approve", "Pole s heslom vyžaduje súhlas.", "auth", target=target)

        texts = [text for text in texts if isinstance(text, str)]
        for category, patterns in self._sensitive_patterns.items():
            if any(pattern.search(text) for pattern in patterns for text in texts):
                return Decision("approve", "Citlivá akcia vyžaduje súhlas.", category, target=target)
        return Decision("allow", target=target)

    @staticmethod
    def _check_batch(args: dict) -> Decision:
        steps = args.get("steps")
        delay = args.get("delay_ms")
        if (
            not isinstance(steps, list) or not 1 <= len(steps) <= 100
            or (delay is not None and (type(delay) is not int or not 0 <= delay <= 5000))
            or args.keys() - {"steps", "delay_ms", "auto_snapshot_id", "stop_on_error", "intent", "approval_id"}
        ):
            return Decision("deny", "Neplatná dávka nástrojov.", "tool")
        for i, step in enumerate(steps):
            if isinstance(step, dict) and not step.keys() - {"tool", "sleep_ms", "args"}:
                tool, sleep, params = step.get("tool"), step.get("sleep_ms"), step.get("args")
                if tool is None and type(sleep) is int and 0 <= sleep <= 30000 and params is None:
                    continue
                if (
                    isinstance(tool, str) and tool and tool != "run_batch" and sleep is None
                    and (params is None or isinstance(params, dict))
                ):
                    continue
            return Decision("deny", f"Neplatný krok dávky {i}.", "tool")
        return Decision("allow")
