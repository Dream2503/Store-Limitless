"""Explicit public FTP settings. No public endpoint is inferred from a LAN IP."""

from dataclasses import dataclass
from ipaddress import IPv4Address
from pathlib import Path
from socket import AF_INET, SOCK_STREAM, getaddrinfo
from typing import Mapping


@dataclass(frozen=True)
class PublicFTPConfig:
    hostname: str
    public_ip: str
    bind_host: str
    port: int
    passive_start: int
    passive_end: int
    certfile: Path
    keyfile: Path

    @property
    def url(self) -> str:
        # VLC uses ftpes:// for explicit FTP over TLS, unlike implicit ftps://.
        return f"ftpes://{self.hostname}:{self.port}"

    @property
    def passive_ports(self) -> range:
        return range(self.passive_start, self.passive_end + 1)

    @classmethod
    def from_environment(cls, env: Mapping[str, str]) -> "PublicFTPConfig | None":
        host = env.get("STORELIMITLESS_FTP_PUBLIC_HOST", "").strip()
        if not host:
            return None
        if any(c in host for c in "/:@?# \\") or not host.isascii():
            raise ValueError("FTP public host must be an IPv4 address or DNS hostname, without scheme or port")
        addresses = {
            row[4][0] for row in getaddrinfo(host, None, AF_INET, SOCK_STREAM)
        }
        if len(addresses) != 1:
            raise ValueError("FTP public host must resolve to exactly one IPv4 address")
        public_ip = IPv4Address(next(iter(addresses)))
        if not public_ip.is_global or public_ip.is_multicast:
            raise ValueError("FTP public host must resolve to a globally routable IPv4 address")
        bind = str(IPv4Address(env.get("STORELIMITLESS_FTP_BIND_HOST", "0.0.0.0")))
        port = int(env.get("STORELIMITLESS_FTP_PORT", "2121"))
        start = int(env.get("STORELIMITLESS_FTP_PASSIVE_START", "50000"))
        end = int(env.get("STORELIMITLESS_FTP_PASSIVE_END", "50031"))
        if not (1024 <= port <= 65535 and 1024 <= start <= end <= 65535):
            raise ValueError("FTP control and passive ports must be between 1024 and 65535")
        if start <= port <= end or end - start + 1 < 32 or end - start + 1 > 128:
            raise ValueError("FTP needs 32-128 passive ports, separate from its control port")
        if port in {5173, 8000, 6379} or any(start <= p <= end for p in (5173, 8000, 6379)):
            raise ValueError("FTP ports must not overlap existing StoreLimitless services")
        cert = env.get("STORELIMITLESS_FTP_TLS_CERT", "").strip()
        key = env.get("STORELIMITLESS_FTP_TLS_KEY", "").strip()
        if not cert or not key:
            raise ValueError("Public FTP requires STORELIMITLESS_FTP_TLS_CERT and STORELIMITLESS_FTP_TLS_KEY")
        certfile, keyfile = Path(cert).expanduser(), Path(key).expanduser()
        if not certfile.is_file() or not keyfile.is_file():
            raise ValueError("Public FTP TLS certificate or private key file does not exist")
        return cls(host, str(public_ip), bind, port, start, end, certfile, keyfile)
