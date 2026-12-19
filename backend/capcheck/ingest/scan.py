"""Virus scanning through a ClamAV daemon (clamd) using its INSTREAM protocol."""

from __future__ import annotations

import socket
import struct
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ScanResult:
    performed: bool
    infected: bool
    detail: str


class VirusScanner(Protocol):
    def scan(self, data: bytes) -> ScanResult: ...


class NoScanner:
    """Used only when no clamd is configured (local development); uploads carry a warning."""

    def scan(self, data: bytes) -> ScanResult:
        return ScanResult(performed=False, infected=False, detail="scanner not configured")


class ClamdScanner:
    # A first scan of a 554-page RHP took 46 s on a small cloud server.
    def __init__(self, host: str, port: int = 3310, timeout: float = 180.0, chunk: int = 64 * 1024):
        self.host, self.port, self.timeout, self.chunk = host, port, timeout, chunk

    def scan(self, data: bytes) -> ScanResult:
        try:
            text = self._ask(data)
        except OSError as exc:  # unreachable or too slow: fail closed, with a reason the person can read
            return ScanResult(True, True, f"the virus scanner did not answer ({type(exc).__name__}); try again")
        if text.endswith("OK"):
            return ScanResult(True, False, "clean")
        if "FOUND" in text:
            return ScanResult(True, True, text.split(":", 1)[-1].strip())
        # Scanner errors fail closed: treat as infected so the file is rejected.
        return ScanResult(True, True, f"scanner error: {text}")

    def _ask(self, data: bytes) -> str:
        with socket.create_connection((self.host, self.port), timeout=self.timeout) as sock:
            sock.sendall(b"zINSTREAM\0")
            for i in range(0, len(data), self.chunk):
                part = data[i:i + self.chunk]
                sock.sendall(struct.pack("!L", len(part)) + part)
            sock.sendall(struct.pack("!L", 0))
            reply = b""
            while not reply.endswith(b"\0"):
                buf = sock.recv(4096)
                if not buf:
                    break
                reply += buf
        return reply.rstrip(b"\0").decode("utf-8", "replace")
