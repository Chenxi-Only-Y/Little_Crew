"""Direct HTTP for configured services. Validate DNS answers once and connect to those IPs."""
from __future__ import annotations

import http.client
import ipaddress
import socket
import urllib.request


class AddressRejected(ValueError):
    pass


def blocked(host: str) -> bool:
    name = host.strip().lower().rstrip(".")
    if name in {"metadata", "metadata.google.internal", "instance-data", "metadata.azure.internal"}:
        return True
    try:
        address = ipaddress.ip_address(name.split("%", 1)[0])
    except ValueError:
        return False
    address = getattr(address, "ipv4_mapped", None) or address
    return (address.is_link_local or address.is_unspecified or address.is_multicast
            or str(address) in {"100.100.100.200", "fd00:ec2::254", "168.63.129.16", "255.255.255.255"})


def _connect(address, timeout, source_address=None, *, public_only=False):
    host, port = address
    if blocked(host):
        raise ValueError("拒绝访问云元数据地址。")
    results = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not results or any(blocked(row[4][0]) or (public_only and not ipaddress.ip_address(row[4][0]).is_global) for row in results):
        raise AddressRejected("拒绝访问云元数据或保留地址。")
    failure = None
    for family, kind, proto, _, endpoint in results:
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(endpoint)
            return sock
        except OSError as exc:
            failure = exc
            sock.close()
    raise failure or OSError("没有可用的服务地址")


def _factory(connection, public_only=False):
    def create(host, **kw):
        client = connection(host, **kw)
        # Keep the original hostname for Host, TLS SNI and certificate validation.
        from functools import partial
        client._create_connection = partial(_connect, public_only=True) if public_only else _connect
        return client
    return create


class _HTTP(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_factory(http.client.HTTPConnection), req)


class _HTTPS(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_factory(http.client.HTTPSConnection, getattr(self, "public_only", False)), req)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def opener(*, public_only=False):
    https = _HTTPS()
    https.public_only = public_only
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _HTTP(), https, _NoRedirect())
