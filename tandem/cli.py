import importlib
import sys

COMMANDS = {
    "gw": "tandem.gateway.server",
    "live": "tandem.live.input_monitor",
    "overlay": "tandem.live.overlay",
    "bar": "tandem.live.bar",
    "exec": "tandem.exec.runner",
    "approve": "tandem.approvals",
    "replay": "tandem.replay",
    "bench": "bench.run",
    "stop": "tandem.state",
    "pause": "tandem.state",
    "resume": "tandem.state",
    "reset": "tandem.state",
    "status": "tandem.state",
}

PASS_NAME = {"stop", "pause", "resume", "reset", "status"}


def entry() -> None:
    sys.exit(main(sys.argv[1:]))


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in COMMANDS:
        print("pouzitie: tandem " + "|".join(COMMANDS))
        return 2
    mod = importlib.import_module(COMMANDS[argv[0]])
    return mod.main(argv if argv[0] in PASS_NAME else argv[1:])
