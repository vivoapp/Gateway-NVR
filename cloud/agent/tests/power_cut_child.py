"""Runs one step and dies without any clean-up just before the Nth line of agent code: `os._exit` runs no
`finally`, and drops what was not flushed. Prints the number of lines when N is never reached."""
import os
import sys
from pathlib import Path

from edge_agent.api import Api
from edge_agent.identity import Identity
from edge_agent.keystore import FileKeyStore
from edge_agent.tickets import Tickets

# Not api.py: it changes nothing on the disk, so a cut inside it equals a cut before or after the request.
FILES = ("state.py", "keystore.py", "identity.py", "tickets.py")


def main(folder: str, step: str, stop_at: int, url: str = "http://127.0.0.1:1") -> None:
    count = 0

    def trace(frame, event, _arg):
        nonlocal count
        if os.path.basename(frame.f_code.co_filename) not in FILES:
            return None
        if event == "line":
            count += 1
            if count == stop_at:
                os._exit(9)
        return trace

    gateway = Identity(Path(folder), FileKeyStore(Path(folder)))
    run = {"first": gateway.prepare_key,
           "again": lambda: gateway.prepare_key(register_again=True),
           "activate": lambda: gateway.activate_pending(gateway.read().pending_key, "test-gateway"),
           "rotate": Tickets(gateway, Api(url), rotation_days=0).rotate_if_due}[step]
    sys.settrace(trace)
    run()
    sys.settrace(None)
    print(count)


main(sys.argv[1], sys.argv[2], int(sys.argv[3]), *sys.argv[4:])
