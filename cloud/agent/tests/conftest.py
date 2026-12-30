import pytest

from edge_agent.api import Api
from edge_agent.config import Config
from edge_agent.identity import Identity
from edge_agent.keystore import FileKeyStore
from helpers import HEALTH, Running
from tools.mock_server import MockBackend


@pytest.fixture
def state_dir(tmp_path):
    d = tmp_path / "vivo-agent"
    d.mkdir(mode=0o700)
    return d


@pytest.fixture
def gateway(state_dir):
    """Call it again for a "restart": nothing is kept in memory."""
    return lambda: Identity(state_dir, FileKeyStore(state_dir))


@pytest.fixture
def enrolled(gateway):
    """An identity that no server knows."""
    kid = gateway().prepare_key().kid
    gateway().activate_pending(kid, "test-gateway")
    return kid


@pytest.fixture
def mock():
    server = MockBackend(ping_interval=0.1).start()
    yield server
    server.stop()


@pytest.fixture
def registered(gateway, mock):
    """This gateway, enrolled at the mock server. Its gateway id."""
    _, code = mock.new_code("gw-1")
    key = gateway().prepare_key()
    assert Api(mock.url).enroll("gw-1", code, key.public_pem) == key.kid
    gateway().activate_pending(key.kid, "gw-1")
    return "gw-1"


@pytest.fixture
def start(state_dir, mock, gateway):
    """Starts the agent in a thread; stops every one of them at the end."""
    running = []

    def start(url=None, days=90, health=lambda _url: HEALTH, channel=mock.channel, action="health", **more):
        cfg = Config(state_dir=state_dir, backend_url=url or mock.url, channel=channel, rotation_days=days,
                     health_action=action)
        running.append(Running(cfg, gateway(), health, **more))
        return running[-1]
    yield start
    for r in running:
        r.stop()
