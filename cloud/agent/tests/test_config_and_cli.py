import re
import subprocess
import sys
from pathlib import Path

import jwt
import pytest

from edge_agent.__main__ import main
from edge_agent.config import load_config
from edge_agent.errors import ConfigError

URL = 'url = "https://vivo.example"'


@pytest.fixture
def config(tmp_path):
    def write(text):
        path = tmp_path / "config.toml"
        path.write_text(text, encoding="utf-8")
        return path
    return write


def test_example_config_is_valid():
    cfg = load_config(Path(__file__).parent.parent / "config.example.toml")
    assert cfg.state_dir.as_posix().endswith("/data/vivo-agent")
    assert cfg.backend_url == "https://develop.vivocontrol.com"
    assert cfg.channel == "Watch::GatewayChannel" and cfg.health_action == "health"
    assert (cfg.rotation_days, cfg.health_url) == (90, "http://127.0.0.1:9101/health")


def test_relative_folder_and_default(config, tmp_path):
    assert load_config(config(f'[agent]\nstate_dir = "state"\n[backend]\n{URL}')).state_dir == tmp_path / "state"
    assert load_config(config(f"[backend]\n{URL}")).state_dir.as_posix().endswith("/data/vivo-agent")


@pytest.mark.parametrize("text", [
    f"[backend]\n{URL}\nurll = 1", f"[backend]\n{URL}\n[agnet]", "backend = 1", "[backend", "",
    f'[backend]\n{URL}\n[agent]\nstate_dir = ""', f"[backend]\n{URL}\n[agent]\nstate_dir = 5",
    '[backend]\nurl = "http://vivo.example"', '[backend]\nurl = "http://localhost.evil.example"',
    '[backend]\nurl = "vivo.example"', '[backend]\nurl = "https://"', '[backend]\nurl = "https://a:b"',
    f'[backend]\n{URL}\nchannel = ""', f"[backend]\n{URL}\n[agent]\nrotation_days = 0",
    f"[backend]\n{URL}\n[agent]\nrotation_days = nan", f'[backend]\n{URL}\n[health]\nurl = "ftp://x"',
    f'[backend]\n{URL}\n[health]\naction = ""', f'[backend]\n{URL}\n[health]\naction = "Not a method"',
    '[backend]\nurl = "https://a.example/?x=1"', '[backend]\nurl = "https://[bad"',
])
def test_wrong_config_is_refused(config, text):
    with pytest.raises(ConfigError):
        load_config(config(text))


def test_a_login_in_the_address_is_refused_and_not_shown(config):
    with pytest.raises(ConfigError) as e:
        load_config(config('[backend]\nurl = "https://user:fake-password@vivo.example"'))
    assert "fake-password" not in str(e.value)


def test_plain_http_only_for_this_machine(config):
    assert load_config(config('[backend]\nurl = "http://127.0.0.1:8080/"')).backend_url == "http://127.0.0.1:8080"


@pytest.fixture
def cli(config, state_dir):
    path = config(f"[agent]\nstate_dir = '{state_dir}'\n[backend]\n{URL}")
    return lambda command: main([command, "--config", str(path)])


def test_status_command(cli, state_dir, gateway, capsys):
    assert cli("status") == 0 and "not enrolled" in capsys.readouterr().out
    kid = gateway().prepare_key().kid
    assert cli("status") == 0 and kid in capsys.readouterr().out
    (state_dir / f"key-{kid}.pem").unlink()
    assert cli("status") == 1 and "key missing" in capsys.readouterr().out


def test_self_test_passes_and_leaves_the_identity_alone(cli, state_dir, enrolled, capsys):
    before = {p.name: p.read_bytes() for p in state_dir.iterdir()}
    assert cli("self-test") == 0
    out = capsys.readouterr().out
    assert "RESULT: PASS" in out and "FAIL" not in out
    assert {p.name: p.read_bytes() for p in state_dir.iterdir()} == before


def test_missing_folder_gives_a_message_not_a_traceback(cli, state_dir, capsys):
    state_dir.rmdir()
    for command in ("status", "self-test"):
        assert cli(command) == 2
        assert "does not exist" in capsys.readouterr().err


def test_only_run_needs_the_websockets_package(tmp_path, state_dir):
    """So that `self-test` works on a gateway with nothing but Ubuntu's own packages."""
    config = tmp_path / "config.toml"
    config.write_text(f"[agent]\nstate_dir = '{state_dir}'\n[backend]\n{URL}")
    code = ("import sys; sys.modules['websockets'] = None; from edge_agent.__main__ import main; "
            f"sys.exit(main(['self-test', '--config', {str(config)!r}]))")
    done = subprocess.run([sys.executable, "-B", "-c", code], cwd=Path(__file__).parent.parent, capture_output=True, text=True)
    assert done.returncode == 0 and "RESULT: PASS" in done.stdout, done.stderr


def test_run_needs_the_channel_name(cli, enrolled, capsys):
    assert cli("run") == 2
    assert "backend.channel is not set" in capsys.readouterr().err


def test_sample_for_the_rails_side(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["sample"]) == 0                                # needs no config and writes no file
    out = capsys.readouterr().out
    assert "PRIVATE" not in out and not list(tmp_path.iterdir())
    pem = out[out.index("-----BEGIN"):out.index("END PUBLIC KEY-----") + 19]
    token = re.search(r"JWS: (\S+)", out)[1]
    assert jwt.decode(token, pem, algorithms=["ES256"], audience="vivo-rails")["iss"] == "sample-gateway"
    assert jwt.get_unverified_header(token)["kid"] in out.split("JWS:")[0]
