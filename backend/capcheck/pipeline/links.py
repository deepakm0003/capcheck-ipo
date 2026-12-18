"""Download a public PDF from a link the analyst pastes: an RHP on SEBI, BSE or the issuer's site.

One request, on the person's click, never a crawler. The link and the time are kept with the
document. NSE is refused by design: the bank told participants NSE has no API and blocks
automated downloads, so its files are downloaded in a browser and uploaded, with the link
recorded as their source.

The server makes the request, so the link is checked first: https only, a public internet
address (no internal or cloud-metadata addresses), every redirect checked the same way, a size
cap, and the bytes must be a PDF. The upload checks (virus scan, active content removed) then
run exactly as for a file.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import unquote, urljoin, urlsplit

import httpx

NSE_HOSTS = ("nseindia.com",)
MAX_REDIRECTS = 3
TIMEOUT_SECONDS = 30
USER_AGENT = "CapCheck document download (one request on a user's click)"


class LinkRefused(ValueError):
    """A link CapCheck will not fetch. `manual` means: download it in a browser and upload it."""

    def __init__(self, message: str, manual: bool = False):
        super().__init__(message)
        self.manual = manual


@dataclass(frozen=True)
class Downloaded:
    data: bytes
    url: str  # the link as given
    final_url: str  # after redirects
    file_name: str


def is_nse(host: str) -> bool:
    host = host.lower().rstrip(".")
    return any(host == h or host.endswith("." + h) for h in NSE_HOSTS)


def _resolve(host: str) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]


def check_link(url: str, resolve: Callable[[str], list[str]] = _resolve) -> str:
    """The host to fetch from, or LinkRefused."""
    parts = urlsplit(url.strip())
    if parts.scheme != "https":
        raise LinkRefused("only https links can be downloaded")
    if parts.username or parts.password:
        raise LinkRefused("links with a user name or password are not accepted")
    host = (parts.hostname or "").lower()
    if not host:
        raise LinkRefused("the link has no host")
    if parts.port not in (None, 443):
        raise LinkRefused("only the standard https port is allowed")
    if is_nse(host):
        raise LinkRefused("NSE does not allow automated downloads. Open the link in your browser, save the file, "
                          "and upload it here: the link is recorded as its source.", manual=True)
    try:
        addresses = resolve(host)
    except OSError as exc:
        raise LinkRefused(f"the host {host} could not be found") from exc
    for a in addresses:
        ip = ipaddress.ip_address(a.split("%")[0])
        if not ip.is_global:
            raise LinkRefused("the link points to a private or internal address")
    return host


def _file_name(resp: httpx.Response, url: str) -> str:
    cd = resp.headers.get("content-disposition", "")
    m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", cd, re.I)
    if m:
        return unquote(m.group(1)).strip()
    last = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    return last if last.lower().endswith(".pdf") else (last or "download") + ".pdf"


def fetch_pdf(url: str, *, max_bytes: int, transport: httpx.BaseTransport | None = None,
              resolve: Callable[[str], list[str]] = _resolve, retry_after_s: float = 2.0) -> Downloaded:
    """One retry when the site does not answer (a dropped connection or a timeout): public sites
    such as SEBI's are sometimes slow for a moment. A refusal (a status code, not a PDF) is final."""
    try:
        return _fetch_pdf(url, max_bytes=max_bytes, transport=transport, resolve=resolve)
    except httpx.TransportError:
        time.sleep(retry_after_s)
        return _fetch_pdf(url, max_bytes=max_bytes, transport=transport, resolve=resolve)


def _fetch_pdf(url: str, *, max_bytes: int, transport: httpx.BaseTransport | None,
               resolve: Callable[[str], list[str]]) -> Downloaded:
    current = url.strip()
    with httpx.Client(transport=transport, timeout=TIMEOUT_SECONDS, follow_redirects=False,
                      headers={"User-Agent": USER_AGENT, "Accept": "application/pdf"}) as client:
        for _ in range(MAX_REDIRECTS + 1):
            check_link(current, resolve)
            with client.stream("GET", current) as resp:
                if resp.is_redirect:
                    current = urljoin(current, resp.headers.get("location", ""))
                    continue
                if resp.status_code != 200:
                    raise LinkRefused(f"the site answered {resp.status_code}; download the file in a browser instead")
                chunks, size = [], 0
                for chunk in resp.iter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        raise LinkRefused(f"the file is larger than the {max_bytes // 1048576} MB limit")
                    chunks.append(chunk)
                data = b"".join(chunks)
                if not data.startswith(b"%PDF-"):
                    raise LinkRefused("the link did not return a PDF (it may be a web page that needs a browser)")
                return Downloaded(data=data, url=url.strip(), final_url=current, file_name=_file_name(resp, current))
    raise LinkRefused("too many redirects")
