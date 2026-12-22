import pytest

from tandem import config, state


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("TANDEM_CONFIG", str(tmp_path / "none.toml"))
    c = config.load(host="default")
    c["paths"]["state_dir"] = str(tmp_path / "st")
    return c


def test_default_idle(cfg):
    assert state.load(cfg).mode == "idle"


def test_update_and_stop(cfg):
    state.update(cfg, mode="run", run_id="r1", step=3)
    assert state.load(cfg).step == 3
    st = state.stop(cfg, "test")
    assert st.mode == "stop" and st.reason == "test" and st.run_id == "r1"


def test_bad_mode(cfg):
    with pytest.raises(ValueError):
        state.update(cfg, mode="dance")


def test_host_merge():
    c = config.load(host="p50")
    assert c["display"]["monitors"][1]["name"] == "DP-1-1"
    assert c["guard"]["hidden_wm_classes"]
