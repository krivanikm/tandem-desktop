import sys
import time
from contextlib import closing
from select import select

from Xlib import display, error
from Xlib.ext import ge, xinput
from Xlib.protocol import rq

from tandem import config, state


_RAW_EVENTS = (xinput.RawMotion, xinput.RawButtonPress, xinput.RawKeyPress)
_RAW_MASK = xinput.RawMotionMask | xinput.RawButtonPressMask | xinput.RawKeyPressMask
_RAW_SOURCE = rq.Struct(rq.Pad(10), xinput.DEVICEID("sourceid"))


def is_synthetic(name: str) -> bool:
    return "XTEST" in name


class PauseController:
    def __init__(self, cfg: dict, now=time.monotonic, load=state.load, update_if=state.update_if):
        self._cfg = cfg
        self._now = now
        self._load = load
        self._update_if = update_if
        self._resume_delay = cfg["live"]["auto_resume_ms"] / 1000
        self._resume_at = now() + self._resume_delay

    def on_physical_input(self) -> None:
        self._resume_at = self._now() + self._resume_delay
        if self._load(self._cfg).mode == "run":
            self._update_if(self._cfg, lambda st: st.mode == "run", mode="pause", reason="user_input")

    def tick(self) -> None:
        if self._resume_delay <= 0 or self._now() < self._resume_at:
            return
        current = self._load(self._cfg)
        if current.mode == "pause" and current.reason == "user_input":
            self._update_if(self._cfg, lambda st: st.mode == "pause" and st.reason == "user_input", mode="run", reason="")


def _device_names(connection: display.Display) -> dict[int, str]:
    reply = connection.xinput_query_device(xinput.AllDevices)
    return {device.deviceid: device.name for device in reply.devices}


def _monitor(connection: display.Display, opcode: int, controller: PauseController) -> None:
    for event_type in _RAW_EVENTS:
        connection.ge_add_event_data(opcode, event_type, _RAW_SOURCE)
    root = connection.screen().root
    root.xinput_select_events([(xinput.AllDevices, _RAW_MASK | xinput.HierarchyChangedMask)])
    devices = _device_names(connection)
    fd = connection.fileno()

    while True:
        pending = connection.pending_events()
        if not pending:
            select([fd], [], [], 0.25)
            pending = connection.pending_events()

        for _ in range(pending):
            event = connection.next_event()
            if event.type != ge.GenericEventCode or event.extension != opcode:
                continue
            if event.evtype == xinput.HierarchyChanged:
                devices = _device_names(connection)
            elif event.evtype in _RAW_EVENTS:
                if not is_synthetic(devices.get(event.data.sourceid, "")):
                    controller.on_physical_input()
        controller.tick()


def main(argv: list[str]) -> int:
    try:
        with closing(display.Display()) as connection:
            extension = connection.query_extension(xinput.extname)
            if extension is None or not connection.has_extension(ge.extname):
                print("tandem live: XInput2 nie je dostupný", file=sys.stderr)
                return 1
            opcode = extension.major_opcode
            version = xinput.XIQueryVersion(
                display=connection.display, opcode=opcode, major_version=2, minor_version=1
            )
            if (version.major_version, version.minor_version) < (2, 1):
                print("tandem live: vyžaduje sa XInput 2.1 alebo novší", file=sys.stderr)
                return 1
            _monitor(connection, opcode, PauseController(config.load()))
    except KeyboardInterrupt:
        pass
    except (error.DisplayError, error.ConnectionClosedError, error.XError) as exc:
        print(f"tandem live: {exc}", file=sys.stderr)
        return 1
    return 0
