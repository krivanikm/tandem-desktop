import pytest

from tandem import config
from tandem.guard import Context, Guard, Window


@pytest.fixture
def guard():
    return Guard(config.load(host="default")["guard"])


def win(id, cls, title, bounds=(0, 0, 800, 600), **kw):
    return Window(id=id, wm_class=cls, title=title, bounds=bounds, **kw)


FF = win(1, "firefox", "Počasie Bratislava — Mozilla Firefox", (0, 0, 1920, 1080), focused=True)
TERM = win(2, "kitty", "bash", (1920, 0, 1920, 1080))
KEE = win(3, "KeePassXC", "Passwords.kdbx - KeePassXC", (100, 100, 600, 400))
IG = win(4, "firefox", "Instagram — Mozilla Firefox", (1920, 0, 1920, 1080))
HIDDEN_WS = win(5, "KeePassXC", "x.kdbx - KeePassXC", (0, 0, 10, 10), visible=False)


def ctx(*wins, **kw):
    return Context(windows=list(wins), **kw)


def test_denied_tool(guard):
    d = guard.check("run_shell", {"command": "ls"}, ctx(FF))
    assert d.action == "deny" and d.category == "tool"


def test_unknown_tool(guard):
    assert guard.check("format_disk", {}, ctx(FF)).action == "deny"


def test_screenshot_masks_visible_hidden_windows(guard):
    d = guard.check("screenshot", {"full_screen": True}, ctx(KEE, FF, HIDDEN_WS))
    assert d.action == "allow"
    assert d.mask == [KEE.bounds]


def test_screenshot_of_hidden_window_denied(guard):
    d = guard.check("screenshot", {"wm_class": "keepassxc"}, ctx(FF, KEE))
    assert d.action == "deny" and d.category == "hidden"


def test_app_state_of_hidden_app_denied(guard):
    d = guard.check("get_app_state", {"app_name_or_bundle_identifier": "KeePassXC"}, ctx(FF, KEE))
    assert d.action == "deny" and d.category == "hidden"


def test_hidden_by_title(guard):
    w = win(9, "electron", "1Password – Vault")
    assert guard.is_hidden(w)
    assert not guard.is_hidden(FF)


def test_click_into_hidden_window_by_point(guard):
    d = guard.check("click", {"x": 300, "y": 300}, ctx(KEE, FF))
    assert d.action == "deny" and d.category == "hidden"
    assert d.target is KEE


def test_click_point_targets_topmost(guard):
    d = guard.check("click", {"x": 50, "y": 50}, ctx(KEE, FF))
    assert d.action == "allow" and d.target is FF


def test_type_into_focused_window(guard):
    d = guard.check("type_text", {"text": "počasie bratislava"}, ctx(TERM, FF))
    assert d.action == "allow" and d.target is FF


def test_social_blocked(guard):
    d = guard.check("click", {"window_id": 4, "x": 2000, "y": 100}, ctx(FF, IG))
    assert d.action == "deny" and d.category == "social"


def test_send_button_by_element_needs_approval(guard):
    c = ctx(FF, elements={(1, "s"): {7: {"role": "push button", "name": "Odoslať"}}})
    d = guard.check("click", {"element_index": 7, "window_id": 1}, c)
    assert d.action == "approve" and d.category == "send"


def test_intent_triggers_approval(guard):
    d = guard.check("click", {"x": 10, "y": 10, "intent": "zaplatiť objednávku"}, ctx(FF))
    assert d.action == "approve" and d.category == "pay"


def test_password_field_needs_auth_approval(guard):
    c = ctx(FF, elements={(1, "s"): {3: {"role": "password text", "name": "Pole"}}})
    d = guard.check("type_text", {"element_index": 3, "text": "abc"}, c)
    assert d.action == "approve" and d.category == "auth"


def test_enter_in_terminal_checks_pending_text(guard):
    c = ctx(win(2, "kitty", "bash", focused=True), pending_text={2: "sudo pacman -S foo"})
    d = guard.check("press_key", {"key": "Return"}, c)
    assert d.action == "approve" and d.category == "system"


def test_enter_combo_detected(guard):
    c = ctx(win(2, "kitty", "bash", focused=True), pending_text={2: "rm -rf ~/x"})
    d = guard.check("press_key", {"key": "ctrl+Return"}, c)
    assert d.action == "approve" and d.category == "delete"


def test_plain_enter_allowed(guard):
    c = ctx(win(2, "kitty", "bash", focused=True), pending_text={2: "ls -la"})
    assert guard.check("press_key", {"key": "Return"}, c).action == "allow"


def test_category_order_send_before_auth(guard):
    d = guard.check("click", {"x": 1, "y": 1, "intent": "send login link"}, ctx(FF))
    assert d.category == "send"


def test_annotate_hidden_point(guard):
    assert guard.check("annotate", {"shape": "box", "x": 150, "y": 150}, ctx(KEE)).action == "deny"


@pytest.mark.parametrize("steps", [
    [], [{"tool": "run_batch"}], [{"sleep_ms": -1}], [{"tool": "click", "sleep_ms": 1}],
    [{"tool": "click", "args": []}], [{"sleep_ms": 1}] * 101,
])
def test_bad_batch_shape(guard, steps):
    assert guard.check("run_batch", {"steps": steps}, ctx(FF)).action == "deny"


def test_batch_only_validates_shape(guard):
    steps = [{"tool": "type_text", "args": {"text": "send"}}, {"tool": "doctor"}]
    c = ctx(FF)
    assert guard.check("run_batch", {"steps": steps}, c).action == "allow"
    assert not c.pending_text


def test_readonly_list_allowed(guard):
    assert guard.check("list_windows", {}, ctx(FF, KEE)).action == "allow"


def test_target_by_title_substring(guard):
    assert guard.target("activate_window", {"title": "počasie"}, ctx(TERM, FF)) is FF


def test_target_none_without_focus(guard):
    assert guard.target("press_key", {"key": "a"}, ctx(TERM)) is None


@pytest.mark.parametrize("tool,args", [
    ("press_key", {"key": "Enter"}), ("type_text", {"text": "ok"}),
    ("click", {}), ("activate_window", {}), ("set_value", {"value": "ok"}),
])
def test_mutation_without_focus_needs_target(guard, tool, args):
    assert guard.check(tool, args, ctx(TERM)).action == "deny"
    assert guard.check(tool, {**args, "window_id": TERM.id}, ctx(TERM)).action == "allow"


def test_point_without_focus(guard):
    d = guard.check("click", {"x": 2000, "y": 100}, ctx(TERM))
    assert d.action == "allow" and d.target is TERM


@pytest.mark.parametrize("extra", [
    {"window_id": 999}, {"wm_class": "missing"}, {"app_id": "keepassxc"},
    {"title": "bratislava"}, {"window_title": "bratislava"}, {"wm_class": "firefox"},
    {"app_name_or_bundle_identifier": "KeePassXC"},
])
def test_all_selectors_and_all_matches(guard, extra):
    hidden = win(9, "firefox", "Bratislava - Authenticate")
    args = {"window_id": 1, **extra}
    tool = "activate_window"
    if "window_title" in extra:
        tool = "click"
    elif "app_name_or_bundle_identifier" in extra:
        tool = "get_app_state"
    assert guard.check(tool, args, ctx(FF, hidden, KEE)).action == "deny"


@pytest.mark.parametrize("key", [
    "tty", "pid", "terminal_pid", "terminal_command", "terminal_cwd", "browser_tab",
    "element_identifier", "other_target", "states", "name",
])
@pytest.mark.parametrize("tool", ["get_app_state", "press_key"])
def test_unverifiable_selector(guard, tool, key):
    d = guard.check(tool, {"window_id": 1, key: "secret"}, ctx(FF))
    assert d.action == "deny" and key in d.reason


@pytest.mark.parametrize("tool", ["click", "scroll", "move_window", "drag"])
def test_hidden_point_overrides_safe_selector(guard, tool):
    args = {"x": 120, "y": 120}
    if tool == "drag":
        args = {"start_x": 10, "start_y": 10, "end_x": 120, "end_y": 120}
    d = guard.check(tool, {"window_id": 1, **args}, ctx(KEE, FF))
    assert d.action == "deny" and d.target is KEE


@pytest.mark.parametrize("extra", [
    {"coordinate_space": "capture"}, {"coordinate_space": "atspi"}, {"relative": True}, {"scale": 1.5}, {"scale": True},
])
def test_unknown_coordinates(guard, extra):
    d = guard.check("click", {"x": 10, "y": 10, **extra}, ctx(FF))
    assert d.action == "deny" and next(iter(extra)) in d.reason


@pytest.mark.parametrize("tool", ["get_app_state", "get_tree_page", "focused_window", "screenshot"])
def test_hidden_focus(guard, tool):
    c = ctx(win(2, "KeePassXC", "Secret", focused=True))
    d = guard.check(tool, {}, c)
    assert d.action == "deny" and d.category == "hidden"
    assert guard.check("screenshot", {"full_screen": True}, c).mask == [(0, 0, 800, 600)]


@pytest.mark.parametrize("args", [
    {"window_id": 2}, {"snapshot_id": "other"}, {"element_index": 9},
])
def test_element_bound_to_window_and_snapshot(guard, args):
    c = ctx(FF, TERM, elements={(1, "current"): {7: {"role": "button", "name": "OK"}}})
    d = guard.check("click", {"element_index": 7, **args}, c)
    assert d.action == "deny" and "najprv get_app_state" in d.reason


@pytest.mark.parametrize("suffix", ["", "\r", "\n"])
def test_combined_text_needs_approval(guard, suffix):
    d = guard.check("type_text", {"text": "do" + suffix}, ctx(FF, pending_text={1: "su"}))
    assert d.action == "approve" and d.category == "system"


@pytest.mark.parametrize("tool, args", [
    ("type_text", {"window_id": 1, "delivery": "focus", "text": "ahoj"}),
    ("press_key", {"window_id": 1, "key": "Return"}),
    ("drag", {"window_id": 1, "delivery": "focus", "start_x": 10, "start_y": 10, "end_x": 20, "end_y": 20}),
])
def test_focused_hidden_window_blocks_input(guard, tool, args):
    safe = win(1, "firefox", "Počasie — Mozilla Firefox", (0, 0, 1920, 1080))
    kee = win(3, "KeePassXC", "Passwords.kdbx - KeePassXC", (100, 100, 600, 400), focused=True)
    d = guard.check(tool, args, ctx(safe, kee))
    assert d.action == "deny" and d.category == "hidden"


def test_focused_social_window_blocks_input(guard):
    safe = win(1, "firefox", "Počasie — Mozilla Firefox", (0, 0, 1920, 1080))
    ig = win(4, "firefox", "Instagram — Mozilla Firefox", (1920, 0, 1920, 1080), focused=True)
    d = guard.check("type_text", {"window_id": 1, "delivery": "focus", "text": "x"}, ctx(safe, ig))
    assert d.action == "deny" and d.category == "social"


def test_screenshot_scale_allowed(guard):
    assert guard.check("press_key", {"key": "Tab", "scale": 0.5}, ctx(FF)).action == "allow"
