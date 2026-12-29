"""Where the gateway's private keys live. The rest of the agent only sees `KeyStore` and `Signer`.

A TPM version later implements the same two classes; it never has to hand out a private key, because
nothing here asks for one.
"""
from __future__ import annotations

import logging
import os
import re
from abc import ABC, abstractmethod
from pathlib import Path

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from .errors import KeyUnavailable, StateError
from .jws import der_to_raw, key_id
from .state import POSIX, check_state_dir, sync_dir, write_atomic

log = logging.getLogger("edge_agent")

_KID = re.compile(r"[A-Za-z0-9_-]{43}")


class Signer(ABC):
    """One key that can sign."""
    kid: str
    public_pem: str

    @abstractmethod
    def sign(self, message: bytes) -> bytes:
        """ECDSA P-256 with SHA-256 over `message`, as raw r || s (64 bytes)."""


class KeyStore(ABC):
    @abstractmethod
    def create(self) -> Signer:
        """Make a new key. It is stored for good before this returns. Existing keys are not touched."""

    @abstractmethod
    def load(self, kid: str) -> Signer:
        """The key with this id. Raises KeyUnavailable; never makes a new key instead."""

    @abstractmethod
    def delete(self, kid: str) -> None:
        """Remove a key. No error when it is already gone."""

    @abstractmethod
    def ids(self) -> set[str]:
        """The ids of all stored keys, usable or not."""


class SoftwareSigner(Signer):
    """A key held in this process's memory."""

    def __init__(self, private: ec.EllipticCurvePrivateKey):
        self._private = private
        self.public_pem = private.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
        self.kid = key_id(self.public_pem)

    @classmethod
    def generate(cls) -> "SoftwareSigner":
        return cls(ec.generate_private_key(ec.SECP256R1()))

    def sign(self, message: bytes) -> bytes:
        return der_to_raw(self._private.sign(message, ec.ECDSA(hashes.SHA256())))

    def private_pem(self) -> bytes:
        return self._private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption())


class FileKeyStore(KeyStore):
    """One file per key, `key-<kid>.pem`, readable by the agent's user only.

    The name says which key it is, so an old and a new key can lie next to each other during a change
    and the identity record alone decides which one is in use.
    """

    def __init__(self, directory: Path):
        self.dir = Path(directory)

    def path(self, kid: str) -> Path:
        if not isinstance(kid, str) or not _KID.fullmatch(kid):     # it becomes a file name
            raise KeyUnavailable("the identity record does not name a valid key")
        return self.dir / f"key-{kid}.pem"

    def create(self) -> Signer:
        check_state_dir(self.dir, writing=True)
        for leftover in self.dir.glob("key-*.pem.tmp"):             # a power cut while a key was written
            try:
                leftover.unlink(missing_ok=True)
            except OSError as e:
                raise StateError(f"cannot remove {leftover}: {e.strerror}") from None
        new = SoftwareSigner.generate()
        write_atomic(self.path(new.kid), new.private_pem())
        stored = self.load(new.kid)                                 # what is on the disk is what we use
        log.info("event=key_created kid=%s", stored.kid)
        return stored

    def load(self, kid: str) -> Signer:
        path = self.path(kid)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            raise KeyUnavailable(f"the key file {path} does not exist") from None
        except OSError as e:
            raise KeyUnavailable(f"cannot read the key file {path}: {e.strerror}") from None
        try:
            private = serialization.load_pem_private_key(data, password=None)
        except (ValueError, TypeError, UnsupportedAlgorithm):
            raise KeyUnavailable(f"the key file {path} is damaged") from None
        if not isinstance(private, ec.EllipticCurvePrivateKey) or not isinstance(private.curve, ec.SECP256R1):
            raise KeyUnavailable(f"the key file {path} does not hold a P-256 key")
        signer = SoftwareSigner(private)
        if signer.kid != kid:
            raise KeyUnavailable(f"the key file {path} holds a different key ({signer.kid})")
        self._close_to_others(path)
        return signer

    def delete(self, kid: str) -> None:
        path = self.path(kid)
        try:
            path.unlink(missing_ok=True)
            sync_dir(self.dir)
        except OSError as e:
            raise StateError(f"cannot delete {path}: {e.strerror}") from None
        log.info("event=key_deleted kid=%s", kid)

    def ids(self) -> set[str]:
        found = {p.name[4:-4] for p in self.dir.glob("key-*.pem")}
        return {kid for kid in found if _KID.fullmatch(kid)}

    @staticmethod
    def _close_to_others(path: Path) -> None:
        if not POSIX:
            return
        mode = os.stat(path).st_mode & 0o777
        if mode & 0o077:
            log.warning("event=key_file_open_to_others path=%s mode=%o (set to 600; find out who changed it)",
                        path, mode)
            try:
                os.chmod(path, 0o600)
            except OSError as e:
                log.error("event=key_file_not_closed path=%s error=%s", path, e.strerror)
