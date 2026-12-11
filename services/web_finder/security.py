"""URL safety, SSRF prevention, DNS validation, robots.txt, and rate limiting."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import time
import urllib.parse
import urllib.robotparser
from dataclasses import dataclass
from typing import Callable

CINEBOT_CRAWLER_USER_AGENT = (
    "CINEBOT-WebFinder/1.0 (+https://github.com/cinebot-project; "
    "independent non-commercial movie discovery bot)"
)
CINEBOT_ROBOTS_TOKEN = "CINEBOT-WebFinder"

TRACKING_QUERY_PARAMS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "fbclid",
        "gclid",
        "mc_cid",
        "mc_eid",
        "ref",
    }
)

logger = logging.getLogger("cinebot.web_finder.security")


class UnsafeURLError(ValueError):
    """Raised when a URL fails scheme, domain, or SSRF safety validation."""


def _is_public_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True only when an IP address is globally routable on the public internet."""
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or not ip_obj.is_global
    ):
        return False

    # Check IPv4-mapped IPv6 addresses (e.g. ::ffff:127.0.0.1)
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return _is_public_ip(ip_obj.ipv4_mapped)

    return True


def _resolve_host_ips(hostname: str, port: int) -> list[str]:
    """Resolve hostname to IP addresses using the system resolver."""
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr:
            ip_str = str(sockaddr[0])
            if ip_str not in ips:
                ips.append(ip_str)
    return ips


@dataclass(frozen=True)
class ValidatedDestination:
    """Validated public URL and its resolved public IP addresses."""

    url: str
    scheme: str
    hostname: str
    port: int
    resolved_ips: tuple[str, ...]


async def validate_public_url(
    raw_url: str,
    *,
    allowed_domains: set[str] | frozenset[str] | None = None,
    resolver: Callable[[str, int], list[str]] | None = None,
) -> ValidatedDestination:
    """Validate URL scheme, host, optional domain scope, and public DNS resolution."""
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise UnsafeURLError("URL must be a non-empty string.")

    cleaned = raw_url.strip()
    parsed = urllib.parse.urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise UnsafeURLError(f"Unsupported URL scheme: {scheme or 'missing'}")

    if parsed.username or parsed.password:
        raise UnsafeURLError("URLs with embedded credentials are not allowed.")

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise UnsafeURLError("URL must include a hostname.")

    if hostname in ("localhost", "localhost.localdomain") or hostname.endswith(".local") or hostname.endswith(".internal"):
        raise UnsafeURLError(f"Local or internal hostname is not allowed: {hostname}")

    if allowed_domains is not None:
        allowed_lower = {d.strip().lower().rstrip(".") for d in allowed_domains if d.strip()}
        if hostname not in allowed_lower:
            raise UnsafeURLError(f"Domain '{hostname}' is outside approved source scope.")

    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise UnsafeURLError("URL contains an invalid port.") from exc

    # Direct IP literal check first
    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if not _is_public_ip(literal_ip):
            raise UnsafeURLError(f"Non-public IP address blocked: {hostname}")
        return ValidatedDestination(
            url=cleaned,
            scheme=scheme,
            hostname=hostname,
            port=port,
            resolved_ips=(str(literal_ip),),
        )

    resolve_fn = resolver or _resolve_host_ips
    try:
        ips = await asyncio.to_thread(resolve_fn, hostname, port)
    except OSError as exc:
        raise UnsafeURLError(f"Could not resolve hostname '{hostname}'.") from exc

    if not ips:
        raise UnsafeURLError(f"Hostname '{hostname}' resolved to no addresses.")

    for ip_str in ips:
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError as exc:
            raise UnsafeURLError(f"Invalid resolved IP address '{ip_str}'.") from exc
        if not _is_public_ip(ip_obj):
            raise UnsafeURLError(
                f"Hostname '{hostname}' resolved to non-public IP address {ip_str}."
            )

    return ValidatedDestination(
        url=cleaned,
        scheme=scheme,
        hostname=hostname,
        port=port,
        resolved_ips=tuple(ips),
    )


def canonicalize_url(raw_url: str) -> str:
    """Normalize a public URL for deduplication (strip fragments and tracking params)."""
    parsed = urllib.parse.urlsplit(raw_url.strip())
    scheme = parsed.scheme.lower()
    hostname = (parsed.hostname or "").lower().rstrip(".")
    port = parsed.port

    netloc = hostname
    if ":" in hostname:
        netloc = f"[{hostname}]"
    if port is not None and not (
        (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    ):
        netloc = f"{netloc}:{port}"

    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    query_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
    filtered_pairs = [
        (k, v)
        for k, v in query_pairs
        if k.lower() not in TRACKING_QUERY_PARAMS and not k.lower().startswith("utm_")
    ]
    filtered_pairs.sort()
    query = urllib.parse.urlencode(filtered_pairs)

    return urllib.parse.urlunsplit((scheme, netloc, path, query, ""))


@dataclass(frozen=True)
class RobotsDecision:
    """Evaluated robots.txt policy for a target URL."""

    allowed: bool
    crawl_delay_seconds: float | None = None
    reason: str = ""


class RobotsPolicy:
    """Parses and caches robots.txt rules per origin using stdlib RobotFileParser."""

    def __init__(self, user_agent: str = CINEBOT_ROBOTS_TOKEN) -> None:
        self._user_agent = user_agent
        self._parsers: dict[str, urllib.robotparser.RobotFileParser | None] = {}

    @staticmethod
    def origin_for(url: str) -> str:
        parsed = urllib.parse.urlsplit(url)
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"

    def set_robots_text(self, origin: str, status_code: int, body: str = "") -> None:
        normalized_origin = origin.rstrip("/").lower()
        if status_code in (401, 403):
            # Strict safety: restricted robots.txt disallows crawling.
            self._parsers[normalized_origin] = None
            return

        parser = urllib.robotparser.RobotFileParser()
        if status_code == 404:
            parser.parse([])
            self._parsers[normalized_origin] = parser
            return

        if 200 <= status_code < 300:
            parser.parse(body.splitlines())
            self._parsers[normalized_origin] = parser
            return

        # Any unexpected/server error fails closed for safety.
        self._parsers[normalized_origin] = None

    def has_policy(self, url: str) -> bool:
        return self.origin_for(url) in self._parsers

    def check_url(self, url: str) -> RobotsDecision:
        origin = self.origin_for(url)
        if origin not in self._parsers:
            return RobotsDecision(allowed=False, reason="robots.txt policy not loaded.")

        parser = self._parsers[origin]
        if parser is None:
            return RobotsDecision(
                allowed=False,
                reason="robots.txt unavailable or restricted access (fail-closed).",
            )

        if not parser.can_fetch(self._user_agent, url):
            return RobotsDecision(
                allowed=False,
                reason=f"Disallowed by robots.txt for {self._user_agent}.",
            )

        delay = parser.crawl_delay(self._user_agent)
        delay_seconds = float(delay) if delay is not None else None
        return RobotsDecision(allowed=True, crawl_delay_seconds=delay_seconds)


class DomainRateLimiter:
    """Enforces per-domain request pacing using monotonic clock timestamps."""

    def __init__(self, default_min_interval: float = 2.0) -> None:
        self._default_min_interval = max(0.0, float(default_min_interval))
        self._last_request_at: dict[str, float] = {}

    async def wait_for_slot(
        self,
        domain: str,
        *,
        min_interval: float | None = None,
    ) -> float:
        key = domain.strip().lower()
        required_gap = max(
            self._default_min_interval,
            0.0 if min_interval is None else float(min_interval),
        )
        now = time.monotonic()
        last = self._last_request_at.get(key)
        waited = 0.0
        if last is not None:
            elapsed = now - last
            remaining = required_gap - elapsed
            if remaining > 0:
                await asyncio.sleep(remaining)
                waited = remaining
        self._last_request_at[key] = time.monotonic()
        return waited
