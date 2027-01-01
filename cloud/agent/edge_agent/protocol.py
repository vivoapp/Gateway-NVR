"""Everything that has to match Vivo Control (Rails), in one place. The mock server uses these names too."""
from dataclasses import dataclass

# All of this is confirmed by the Rails side: change it only after they say so.
ALG = "ES256"
TYP = "JWT"
AUDIENCE = "vivo-rails"
PURPOSE_TICKET = "ticket"
PURPOSE_ROTATE = "rotate"
NONCE_BYTES = 16

ENROLL_PATH = "/api/gateway/v1/enroll"
TICKET_PATH = "/api/gateway/v1/tickets"
ROTATE_PATH = "/api/gateway/v1/keys/rotate"
CABLE_PATH = "/cable"                           # the ticket goes into the address: ?token=<ticket>
CABLE_SUBPROTOCOL = "actioncable-v1-json"

# Enroll: {"gateway_id", "code", "algorithm", "public_key"}. The answer holds the key id, not the gateway id.
ENROLL_GATEWAY_ID = "gateway_id"
ENROLL_CODE = "code"
ENROLL_ALGORITHM = "algorithm"
ENROLL_PUBLIC_KEY = "public_key"
ENROLL_KEY_ID = "kid"                           # in the answer
# Ticket: {"jws": "<signed message>"}. The answer: {"ticket": "vgt_...", "expires_at": ...}
TICKET_REQUEST = "jws"
TICKET_FIELD = "ticket"
TICKET_EXPIRES = "expires_at"                   # not used: a ticket is used at once
# Rotate: {"algorithm", "public_key", "old_jws", "new_jws"}: the new key, and the signed message once from each key.
# The new key is not in the signed message. What the answer holds is not described; a ticket with the new key proves it.
ROTATE_ALGORITHM = "algorithm"
ROTATE_PUBLIC_KEY = "public_key"
ROTATE_BY_OLD = "old_jws"
ROTATE_BY_NEW = "new_jws"

# Errors: {"error": {"code": ..., "message": ..., "correlation_id": ...}}
ERROR_FIELD = "error"
ERROR_CODE = "code"
ERROR_MESSAGE = "message"
ERROR_CORRELATION_ID = "correlation_id"         # lets the Rails side find the request in their log
CLOCK_SKEW = "clock_skew"                       # 401, with server_time
SERVER_TIME = "server_time"                     # inside "error", as text: ISO 8601, UTC
UNKNOWN_KEY = "unknown_key"                     # 401: this key is not enrolled. Not one of the 403 answers below
REPLAYED = "replayed"                           # 401
KEY_REVOKED = "key_revoked"                     # 403: also a key that a rotation or a new enrollment has replaced
KEY_RETIRING = "key_retiring"                   # 403, to a rotation: the old key was replaced by an earlier rotation
GATEWAY_DISABLED = "gateway_disabled"           # 403
TICKET_INVALID = "ticket_invalid"               # Action Cable disconnect, with reconnect: true
GATEWAY_KEY_REVOKED = "gateway_key_revoked"     # the same with reconnect: false, as the answer to a health message:
                                                # the key that got this connection's ticket has ended
CLOCK_WINDOW = 60                               # seconds, either way
NONCE_MEMORY = 300
TICKET_LIFETIME = 60
OLD_KEY_LIFETIME = 24 * 3600                    # after a rotation, unless the new key gets a ticket first

# A message is {"action": <name>, "gateway_id": <own id>, ...}. Action Cable itself reads "action" and calls the
# channel's method of that name. The names are settings, not constants: "health" is the only one so far.
ACTION = "action"
GATEWAY_ID = "gateway_id"


@dataclass(frozen=True)
class Timing:
    """Seconds. The tests use shorter ones."""
    ping_interval: float = 3                    # Rails sends the pings
    missed_pings: int = 3                       # then the connection counts as dead
    health_interval: float = 30                 # Rails shows a gateway as offline after 90
    backoff_initial: float = 1
    backoff_max: float = 60
    jitter: float = 0.2                         # up to this share is added
    stable_after: float = 60                    # a connection this old resets the backoff
    slow_initial: float = 600                   # after "revoked or refused"
    slow_max: float = 3600
    request_timeout: float = 10
    not_ready_retry: float = 30                 # not enrolled or key missing: look again
    rotate_retry: float = 60                    # a rotation that did not get through
    rotate_refused_retry: float = 3600          # a rotation that Rails refused
