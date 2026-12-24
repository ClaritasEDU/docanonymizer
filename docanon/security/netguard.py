"""The only way this product opens an outbound connection with raw data.

`LocalHTTP` sends to one enrolled origin and nowhere else:
  - http is allowed on this machine only; any other host needs https, with the
    certificate checked against the CA named at enrolment;
  - the name is resolved once, every address is checked, and the socket is
    opened to that checked address, so a DNS answer that changes a moment
    later cannot move the traffic;
  - redirects are refused, proxy environment variables are ignored.

`trusted_internal` is for a service administrator only (a model container on
the same private container network). It is set by deployment configuration,
never from the UI or an API call.
"""

from __future__ import annotations

import re
import ipaddress
import socket
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter

from ..core.errors import EgressDenied, ModelError

_LOOPBACK_NAMES = {"localhost", "localhost.localdomain"}


@dataclass(frozen=True)
class Target:
    scheme: str
    host: str
    port: int
    address: str          # the checked address the socket will use


def _ok_address(ip, lan: bool) -> bool:
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        return True
    if ip.is_unspecified or ip.is_link_local or ip.is_multicast or ip.is_reserved:
        return False                                    # 169.254.169.254 is metadata
    return lan and ip.is_private


def check_origin(url: str, trusted_internal: frozenset[str] = frozenset()) -> Target:
    """Resolve and validate. Raises EgressDenied; the message has no URL in it."""
    try:
        u = urlsplit(url)
        port = u.port
    except ValueError:
        raise EgressDenied("that is not a valid address") from None
    host = (u.hostname or "").lower().rstrip(".")
    if u.scheme not in ("http", "https") or not host or u.username or u.password or u.query or u.fragment:
        raise EgressDenied("the address must look like http://127.0.0.1:11434")
    port = port or (443 if u.scheme == "https" else 80)
    try:
        ips = [ipaddress.ip_address(host.split("%")[0])]
    except ValueError:
        if host in _LOOPBACK_NAMES:
            ips = [ipaddress.ip_address("127.0.0.1")]
        else:
            try:
                infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            except (socket.gaierror, UnicodeError):
                raise EgressDenied("that host name does not resolve") from None
            ips = [ipaddress.ip_address(i[4][0].split("%")[0]) for i in infos]
    if not ips or not all(_ok_address(ip, lan=True) for ip in ips):
        raise EgressDenied("only this machine or an enrolled local server is allowed; "
                           "there is no override")
    loop = all(getattr(ip, "ipv4_mapped", None) and ip.ipv4_mapped.is_loopback or ip.is_loopback for ip in ips)
    if not loop and u.scheme != "https" and f"{host}:{port}" not in trusted_internal:
        raise EgressDenied("a server on another machine must use https with a verified certificate")
    return Target(u.scheme, host, port, str(ips[0]))


class _Pinned(HTTPAdapter):
    """Connects to the checked address while TLS still verifies the name."""

    def __init__(self, target: Target):
        self.target = target
        super().__init__(max_retries=0)

    def init_poolmanager(self, *a, **kw):
        if self.target.scheme == "https":
            kw["server_hostname"] = self.target.host
            kw["assert_hostname"] = self.target.host
        super().init_poolmanager(*a, **kw)


class LocalHTTP:
    def __init__(self, base_url: str, ca_file: Optional[str] = None,
                 client_cert: Optional[tuple[str, str]] = None,
                 trusted_internal: frozenset[str] = frozenset()):
        self.base_url = base_url.rstrip("/")
        self.ca_file, self.client_cert, self.trusted = ca_file, client_cert, trusted_internal

    def request(self, method: str, path: str, *, headers: Optional[dict] = None, raise_on_redirect: bool = True, **kw) -> requests.Response:
        if not path.startswith("/") or "://" in path:
            raise EgressDenied("invalid request path")
        t = check_origin(self.base_url, self.trusted)
        base_path = urlsplit(self.base_url).path.rstrip("/")
        addr = f"[{t.address}]" if ":" in t.address else t.address
        s = requests.Session()
        s.trust_env = False
        s.mount(f"{t.scheme}://", _Pinned(t))
        hostname = f"[{t.host}]" if ":" in t.host else t.host
        h = {"Host": f"{hostname}:{t.port}", **(headers or {})}
        kw.pop("allow_redirects", None)
        r = s.request(method, f"{t.scheme}://{addr}:{t.port}{base_path}{path}", headers=h,
                      allow_redirects=False, verify=self.ca_file or True, cert=self.client_cert, **kw)
        if raise_on_redirect and (r.is_redirect or r.status_code in (300, 301, 302, 303, 305, 307, 308)):
            r.close()
            raise EgressDenied("the server answered with a redirect, which is never followed")
        return r


_CLOUD_NAME = re.compile(r"(?:^|[:\-])cloud$", re.I)


def refuse_forwarding(http: LocalHTTP, model: str, headers: Optional[dict] = None, *, ollama: bool = True) -> None:
    """A local address is not enough: Ollama can pass a "cloud" model's prompts
    on to an outside server. Ask what the model is before any text is sent.
    No clear answer means no text. Only a server used in the OpenAI style may
    not know the question, because it need not be Ollama."""
    if _CLOUD_NAME.search(model or ""):
        raise EgressDenied("this is a cloud model: the local server would send the text to an outside company")
    r = http.request("POST", "/api/show", json={"model": model}, headers=headers, timeout=(10, 30))
    if not ollama and r.status_code in (404, 405):
        return
    try:
        info = r.json() if r.status_code == 200 else None
    except ValueError:
        info = None
    if not isinstance(info, dict):
        raise ModelError("the model is not installed on that server" if r.status_code == 404 else
                         "the local model server did not say where this model runs", code="model_unavailable")
    if (info.get("remote_host") or info.get("remote_model")):
        raise EgressDenied("this model runs on an outside server: the local server would send the text there")
