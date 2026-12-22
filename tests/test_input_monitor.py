from dataclasses import replace
from functools import partial
from struct import pack
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from Xlib.ext import ge, xinput

from tandem import cli, state
from tandem.live import input_monitor


@pytest.fixture
def make_controller():
    def make(mode, reason="", auto_resume_ms=3000):
        cfg = {"live": {"auto_resume_ms": auto_resume_ms}}
        current = state.State(mode=mode, reason=reason)
        now = Mock(return_value=10.0)
        load = Mock(side_effect=lambda cfg: current)

        def update(cfg, **changes):
            nonlocal current
            current = replace(current, **changes)
            return current

        save = Mock(side_effect=update)

        def update_if(cfg, when, **changes):
            if not when(current):
                return None
            return save(cfg, **changes)

        return input_monitor.PauseController(cfg, now, load, update_if), cfg, now, save

    return make


def test_physical_input_pauses_running_agent(make_controller):
    controller, cfg, _, save = make_controller("run")

    controller.on_physical_input()
    controller.on_physical_input()

    save.assert_called_once_with(cfg, mode="pause", reason="user_input")


@pytest.mark.parametrize("mode, reason", [("idle", ""), ("stop", "kill switch"), ("pause", "manual")])
def test_other_states_are_unchanged(make_controller, mode, reason):
    controller, _, now, save = make_controller(mode, reason)

    controller.on_physical_input()
    now.return_value = 20.0
    controller.tick()

    save.assert_not_called()


def test_auto_resume_waits_after_latest_input(make_controller):
    controller, cfg, now, save = make_controller("run", auto_resume_ms=1500)
    controller.on_physical_input()
    now.return_value = 11.0
    controller.on_physical_input()

    now.return_value = 12.499
    controller.tick()
    save.assert_called_once_with(cfg, mode="pause", reason="user_input")

    now.return_value = 12.5
    controller.tick()
    controller.tick()
    assert save.call_args_list == [
        call(cfg, mode="pause", reason="user_input"),
        call(cfg, mode="run", reason=""),
    ]


def test_auto_resume_can_be_disabled(make_controller):
    controller, cfg, now, save = make_controller("run", auto_resume_ms=0)

    controller.on_physical_input()
    now.return_value = 100.0
    controller.tick()

    save.assert_called_once_with(cfg, mode="pause", reason="user_input")


def test_existing_user_input_pause_waits_after_startup(make_controller):
    controller, cfg, now, save = make_controller("pause", "user_input")

    controller.tick()
    save.assert_not_called()

    now.return_value = 13.0
    controller.tick()
    save.assert_called_once_with(cfg, mode="run", reason="")


@pytest.mark.parametrize(
    "name, expected",
    [
        ("Virtual core XTEST pointer", True),
        ("Virtual core XTEST keyboard", True),
        ("ThinkPad TrackPoint", False),
        ("", False),
    ],
)
def test_is_synthetic(name, expected):
    assert input_monitor.is_synthetic(name) is expected


def test_main_filters_raw_events_by_source_and_refreshes_devices(monkeypatch):
    opcode = 131
    wire_display = SimpleNamespace(ge_event_data={})
    connection = Mock(display=wire_display)
    connection.query_extension.return_value = SimpleNamespace(major_opcode=opcode)
    connection.ge_add_event_data.side_effect = partial(ge.add_event_data, connection)
    connection.fileno.return_value = 9
    connection.xinput_query_device.side_effect = [
        SimpleNamespace(devices=[
            SimpleNamespace(deviceid=3, name="Keyboard"),
            SimpleNamespace(deviceid=4, name="XTEST keyboard"),
        ]),
        SimpleNamespace(devices=[
            SimpleNamespace(deviceid=3, name="Keyboard"),
            SimpleNamespace(deviceid=4, name="Mouse"),
            SimpleNamespace(deviceid=5, name="XTEST pointer"),
        ]),
    ]
    events = [
        (opcode, xinput.RawKeyPress, 3, 4),
        (opcode, xinput.RawKeyPress, 4, 3),
        (opcode, xinput.HierarchyChanged, 0, 0),
        (opcode, xinput.RawMotion, 3, 5),
        (opcode, xinput.RawMotion, 3, 4),
        (opcode, xinput.RawButtonPress, 5, 4),
        (opcode, xinput.RawKeyRelease, 3, 3),
        (opcode + 1, xinput.RawMotion, 3, 3),
    ]
    connection.pending_events.side_effect = [0, len(events), 0, 0, 0]

    def next_event():
        extension, event_type, deviceid, sourceid = events[connection.next_event.call_count - 1]
        packet = pack(
            "=BBHIHHIIHHII", ge.GenericEventCode, extension, 0, 0, event_type,
            deviceid, 0, 0, sourceid, 0, 0, 0,
        )
        return ge.GenericEvent(binarydata=packet, display=wire_display)

    connection.next_event.side_effect = next_event
    controller = Mock()
    physical = []
    controller.on_physical_input.side_effect = lambda: physical.append(connection.next_event.call_count)
    cfg = {"live": {"auto_resume_ms": 3000}}
    query_version = Mock(return_value=SimpleNamespace(major_version=2, minor_version=1))
    wait = Mock(side_effect=[([9], [], []), ([], [], []), KeyboardInterrupt])
    monkeypatch.setattr(input_monitor.display, "Display", Mock(return_value=connection))
    monkeypatch.setattr(input_monitor.xinput, "XIQueryVersion", query_version)
    monkeypatch.setattr(input_monitor.config, "load", lambda: cfg)
    monkeypatch.setattr(input_monitor, "PauseController", Mock(return_value=controller))
    monkeypatch.setattr(input_monitor, "select", wait)

    assert cli.main(["live"]) == 0

    query_version.assert_called_once_with(
        display=wire_display, opcode=opcode, major_version=2, minor_version=1
    )
    mask = (
        xinput.RawKeyPressMask | xinput.RawButtonPressMask | xinput.RawMotionMask
        | xinput.HierarchyChangedMask
    )
    connection.screen.return_value.root.xinput_select_events.assert_called_once_with(
        [(xinput.AllDevices, mask)]
    )
    assert connection.xinput_query_device.call_args_list == [call(xinput.AllDevices)] * 2
    assert wait.call_args_list == [call([9], [], [], 0.25)] * 3
    assert physical == [2, 5, 6]
    assert controller.tick.call_count == 2
    connection.close.assert_called_once_with()


def test_auto_resume_does_not_override_concurrent_stop(tmp_path):
    cfg = {"live": {"auto_resume_ms": 1000}, "paths": {"state_dir": str(tmp_path)}}
    state.save(cfg, state.State(mode="pause", reason="user_input"))
    now = Mock(return_value=10.0)
    stale = state.State(mode="pause", reason="user_input")
    controller = input_monitor.PauseController(cfg, now, lambda cfg: stale)
    state.save(cfg, state.State(mode="stop", reason="kill switch"))
    now.return_value = 20.0
    controller.tick()
    assert state.load(cfg).mode == "stop"
