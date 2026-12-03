"""Feed URL normalization and validation."""

import ipaddress
from urllib.parse import urlsplit, urlunsplit


class InvalidFeedURLError(ValueError):
    pass


_DEFAULT_PORTS = {"http": 80, "https": 443}


def normalize_feed_url(raw: str, *, allow_private: bool = False) -> str:
    """Canonical form used for feed identity, so trivially different URLs share one Feed row."""
    value = raw.strip()
    if not value:
        raise InvalidFeedURLError("URL is empty")
    lowered = value.lower()
    # feed:// and feed:https:// are legacy browser-handler schemes for subscribing.
    if lowered.startswith("feed:https://") or lowered.startswith("feed:http://"):
        value = value[5:]
    elif lowered.startswith("feed://"):
        value = "http://" + value[7:]
    elif "://" not in value:
        value = "http://" + value

    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError as exc:
        raise InvalidFeedURLError(f"malformed URL: {exc}") from exc
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS:
        raise InvalidFeedURLError(f"unsupported scheme {scheme!r}")
    host = (parts.hostname or "").rstrip(".")
    if not host:
        raise InvalidFeedURLError("URL has no host")
    if not allow_private:
        _reject_private_host(host)

    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise InvalidFeedURLError(f"invalid hostname: {exc}") from exc
    if ":" in host:
        host = f"[{host}]"
    netloc = host if port in (None, _DEFAULT_PORTS[scheme]) else f"{host}:{port}"
    if parts.username:
        raise InvalidFeedURLError("credentials in feed URLs are not supported")
    return urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))


def _reject_private_host(host: str) -> None:
    # shortcut: only literal IPs and localhost are checked; a hostile DNS name can still resolve
    # to a private address. Resolve and pin the IP in the fetcher if this runs multi-tenant.
    if host == "localhost" or host.endswith(".localhost"):
        raise InvalidFeedURLError("private hosts are not allowed")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return
    if (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
        or address.is_unspecified
    ):
        raise InvalidFeedURLError("private hosts are not allowed")
