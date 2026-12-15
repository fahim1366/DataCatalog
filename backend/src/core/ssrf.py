from __future__ import annotations

import ipaddress
import socket
from typing import Union

from fastapi import HTTPException, status

_IPAddr = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]

_LINK_LOCAL_V4 = ipaddress.ip_network("169.254.0.0/16")
_UNSPECIFIED_V4 = ipaddress.ip_network("0.0.0.0/8")


def _check_ip_allowed(ip: _IPAddr) -> None:
    """Validate that a single IP address is not loopback, link-local, metadata, unspecified, multicast, or reserved."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if (
        ip.is_loopback
        or ip.is_link_local
        or ip.is_unspecified
        or ip.is_multicast
        or ip.is_reserved
        or (isinstance(ip, ipaddress.IPv4Address) and (ip in _LINK_LOCAL_V4 or ip in _UNSPECIFIED_V4))
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="آدرس میزبان نامعتبر است: دسترسی به محدوده‌های داخلی/محلی یا متادیتا مجاز نیست.",
        )


def validate_target_host(host: str) -> None:
    """
    Centralized SSRF host validator for database connections.
    Allows public IPs and RFC 1918 private networks (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16)
    while blocking localhost, loopback, link-local/cloud metadata, unspecified, multicast,
    reserved, IPv4-mapped IPv6 bypasses, and unresolvable hostnames.
    """
    clean_host = (host or "").strip()
    if clean_host.startswith("[") and clean_host.endswith("]"):
        clean_host = clean_host[1:-1].strip()

    if not clean_host:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="آدرس میزبان نمی‌تواند خالی باشد.",
        )

    lowered = clean_host.lower().rstrip(".")
    if lowered == "localhost" or lowered.endswith(".localhost"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="اتصال به localhost مجاز نیست.",
        )

    # Check if host is a literal IP address
    try:
        ip_obj = ipaddress.ip_address(clean_host)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        _check_ip_allowed(ip_obj)
        return

    # Otherwise resolve hostname via DNS and validate all resolved IPs
    try:
        addr_info = socket.getaddrinfo(clean_host, None)
    except socket.gaierror as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="نام میزبان قابل تفکیک (DNS) نیست.",
        ) from exc

    if not addr_info:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="نام میزبان هیچ آدرس IP معتبری برنگرداند.",
        )

    for family, _, _, _, sockaddr in addr_info:
        ip_str = sockaddr[0]
        # Strip IPv6 scope id if present (e.g. fe80::1%eth0)
        if "%" in ip_str:
            ip_str = ip_str.split("%", 1)[0]
        resolved_ip = ipaddress.ip_address(ip_str)
        _check_ip_allowed(resolved_ip)
