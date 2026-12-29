"""The agent as its own process, with the short times of the tests. Prints BIND if it ever opens a port."""
import json
import logging
import sys
import threading
from pathlib import Path

sys.addaudithook(lambda event, args: print("BIND", args[1], flush=True) if event == "socket.bind" else None)

from edge_agent.agent import Agent
from edge_agent.config import Config
from edge_agent.identity import Identity
from edge_agent.keystore import FileKeyStore
from edge_agent.protocol import Timing

folder, url, channel, health_url, timing, days = sys.argv[1:]
logging.basicConfig(level="INFO", stream=sys.stdout, format="%(levelname)s %(message)s")
cfg = Config(Path(folder), url, channel, health_url, rotation_days=float(days))
Agent(cfg, Identity(cfg.state_dir, FileKeyStore(cfg.state_dir)), Timing(**json.loads(timing))).run(threading.Event())
