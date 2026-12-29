"""The temporary test_token option. Delete together with edge_agent/simple_token.py."""
import logging
import os

import pytest

from edge_agent.__main__ import main
from edge_agent.agent import CONNECTED, OFFLINE, REVOKED
from edge_agent.config import Config, load_config
from edge_agent.errors import ConfigError
from edge_agent.simple_token import TOKEN_MISSING
from helpers import HEALTH, Line, Running, wait_until

TOKEN = "fake+token/for=tests&only"                             # with characters that an address would change


@pytest.fixture
def token_file(tmp_path, mock):
    mock.new_code("gw-1")
    mock.simple_tokens[TOKEN] = "gw-1"
    path = tmp_path / "gateway.token"
    path.write_text(TOKEN + "\n")
    path.chmod(0o600)
    return path


@pytest.fixture
def start_with_token(state_dir, mock, token_file):
    running = []

    def start(url=None, **more):
        cfg = Config(state_dir, url or mock.url, mock.channel, test_token_file=token_file, test_token_gateway_id="gw-1")
        running.append(Running(cfg, None, lambda _url: HEALTH, **more))
        return running[-1]
    yield start
    for r in running:
        r.stop()


def test_connects_reports_and_reconnects(mock, start_with_token, state_dir, caplog, capfd):
    caplog.set_level(1)
    line = Line(mock.port)
    try:
        agent = start_with_token(line.url)
        agent.wait_for(CONNECTED)
        wait_until(lambda: mock.gateways["gw-1"].health)
        assert mock.gateways["gw-1"].health[0][1] == HEALTH
        line.cut("silent")
        agent.wait_for(OFFLINE)
        line.repair()
        agent.wait_for(CONNECTED)
    finally:
        line.close()
    agent.stop()
    assert mock.requests == [] and not list(state_dir.glob("key-*"))            # no key, no ticket requests
    seen = caplog.text + "".join(capfd.readouterr()) + "".join(f.read_text() for f in state_dir.iterdir())
    assert "event=test_token_in_use" in seen
    assert TOKEN not in seen and "token=" not in seen and "fake" not in seen


def test_refused_token_then_a_new_one(mock, start_with_token, token_file):
    """The new token is used at once, not after the 10 minutes of "revoked or refused"."""
    agent = start_with_token(timing={"slow_initial": 600, "slow_max": 3600})
    agent.wait_for(CONNECTED)
    del mock.simple_tokens[TOKEN]
    mock.disconnect("gw-1", "unauthorized", reconnect=False)
    agent.wait_for(REVOKED)
    mock.simple_tokens["fake-second"] = "gw-1"
    token_file.write_text("fake-second")
    agent.wait_for(CONNECTED)


@pytest.mark.parametrize("content", [None, "", "two words", "two\nlines", "\u00e9"], ids=range(5))
def test_unusable_file(mock, start_with_token, token_file, content, caplog):
    if content is None:
        token_file.unlink()
    else:
        token_file.write_text(content, encoding="utf-8")
    agent = start_with_token()
    detail = agent.wait_for(TOKEN_MISSING)["detail"]
    assert "two" not in detail and mock.cable_requests == []
    token_file.write_text(TOKEN)
    token_file.chmod(0o600)
    agent.wait_for(CONNECTED)


@pytest.mark.skipif(os.name != "posix", reason="Windows has no file mode")
@pytest.mark.parametrize("mode", [0o644, 0o640])
def test_file_open_to_others_is_refused(mock, start_with_token, token_file, mode):
    token_file.chmod(mode)
    assert "set it to 600" in start_with_token().wait_for(TOKEN_MISSING)["detail"]
    assert mock.cable_requests == []


def write(tmp_path, state_dir, more=""):
    path = tmp_path / "config.toml"
    path.write_text(f"[agent]\nstate_dir = '{state_dir}'\n[backend]\nurl = 'https://vivo.example'\n{more}")
    return path


def test_config(tmp_path, state_dir):
    assert load_config(write(tmp_path, state_dir)).test_token_file is None      # off by default
    cfg = load_config(write(tmp_path, state_dir, "[test_token]\nfile = 'gateway.token'\ngateway_id = 'g'"))
    assert (cfg.test_token_file, cfg.test_token_gateway_id) == (tmp_path.resolve() / "gateway.token", "g")
    for wrong in ("", "file = 'x'", "gateway_id = 'g'", "file = 5\ngateway_id = 'g'",
                  "file = 'x'\ngateway_id = 'g'\ntoken = 'fake-secret'"):
        with pytest.raises(ConfigError) as e:
            load_config(write(tmp_path, state_dir, f"[test_token]\n{wrong}"))
        assert "fake-secret" not in str(e.value)


def test_status_command_says_it_is_a_test(tmp_path, state_dir, token_file, capsys, caplog):
    config = write(tmp_path, state_dir, f"[test_token]\nfile = '{token_file}'\ngateway_id = 'gw-1'")
    caplog.set_level(logging.DEBUG)
    assert main(["status", "--config", str(config)]) == 0
    assert "TEST ONLY" in (out := capsys.readouterr().out) and TOKEN not in out
    token_file.unlink()
    assert main(["status", "--config", str(config)]) == 1
    assert TOKEN_MISSING in capsys.readouterr().out
