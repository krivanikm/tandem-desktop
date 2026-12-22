import os
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"


def host_key() -> str:
    env = os.environ.get("TANDEM_HOST")
    if env:
        return env
    try:
        product = Path("/sys/class/dmi/id/product_version").read_text().strip().lower()
    except OSError:
        product = ""
    return product.removeprefix("thinkpad").strip() or "default"


def merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v)
        else:
            out[k] = v
    return out


def expand(value: str) -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return Path(os.path.expanduser(value.replace("$XDG_RUNTIME_DIR", runtime)))


def load(host: str | None = None, extra: Path | None = None) -> dict:
    cfg = tomllib.loads((CONFIG_DIR / "default.toml").read_text())
    host_file = CONFIG_DIR / "hosts" / f"{host or host_key()}.toml"
    if host_file.exists():
        cfg = merge(cfg, tomllib.loads(host_file.read_text()))
    user_file = extra or Path(os.environ.get("TANDEM_CONFIG", "~/.config/tandem/config.toml")).expanduser()
    if user_file.exists():
        cfg = merge(cfg, tomllib.loads(user_file.read_text()))
    cfg["host"] = host or host_key()
    return cfg


def path(cfg: dict, key: str) -> Path:
    return expand(cfg["paths"][key])
