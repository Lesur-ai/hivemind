"""Small pure validators for inactive directory values; diagnostics are fixed."""

from datetime import datetime
from ipaddress import ip_address, ip_network
import json
import re
from urllib.parse import urlsplit, parse_qsl, unquote
import idna

from .values import IdentityValidationError


def deny(code):
    raise IdentityValidationError("directory_" + code) from None


def text(value, limit=1024):
    if (type(value) is not str or not value.strip() or len(value) > limit
            or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        deny("text")
    return value


def integer(value, minimum=0, maximum=2**63-1):
    if type(value) is not int or not minimum <= value <= maximum:
        deny("integer")
    return value


def utc(value):
    if type(value) is not str or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z", value):
        deny("utc")
    try:
        stamp = datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError:
        deny("utc")
    if stamp.year < 1970:
        deny("utc")
    return stamp


def nested(value, models):
    if type(value) not in models:
        deny("nested_type")
    value.__post_init__()


def sequence(value, validate, minimum=0, maximum=32):
    if type(value) is not tuple or not minimum <= len(value) <= maximum:
        deny("sequence")
    for item in value:
        validate(item)
    if len(set(value)) != len(value):
        deny("duplicate")


def domain(value):
    text(value, 253)
    try:
        encoded = idna.encode(value, uts46=True, transitional=False, std3_rules=True).decode("ascii").lower()
    except idna.IDNAError:
        deny("domain")
    if encoded != value or not value.isascii() or value.endswith("."):
        deny("domain")
    return value


PRIVATE_NETWORKS = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))
# Closed contract, deliberately independent of changing ipaddress classifications.
EXCLUDED_NETWORKS = tuple(map(ip_network, (
    "0.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "192.0.0.0/24", "192.0.2.0/24", "192.88.99.0/24", "198.18.0.0/15",
    "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
    "2001::/23", "2001:db8::/32", "2002::/16", "3fff::/20",
)))
NATIVE_IPV6 = ip_network("2000::/3")


def literal_address(host):
    if "%" in host:
        deny("url_literal")
    try:
        address = ip_address(host)
    except ValueError:
        if re.fullmatch(r"(?:[0-9]+|0[xX][0-9a-fA-F]*)", host.rstrip(".").rsplit(".", 1)[-1]):
            deny("url_literal")
        return None
    # Mapped formatting changed in Python3.13; compatible forms also have no
    # native IPv6 identity here. Reject before any formatting or classification.
    if address.version == 6 and (address.ipv4_mapped is not None or int(address) < 2**32):
        deny("url_literal")
    return address


def member(address, networks):
    return any(address.version == net.version and address in net for net in networks)


def https(value, query=True):
    text(value, 2048)
    if any(c.isspace() for c in value) or "\\" in value:
        deny("url")
    try:
        parsed = urlsplit(value)
        if (not value.startswith("https://") or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.fragment or "#" in value
                or (not query and (parsed.query or "?" in value))):
            deny("url")
        port = parsed.port
        if port is not None and not 1 <= port <= 65535:
            deny("url")
        # Authority host syntax is strict; issuer spelling itself is retained.
        if literal_address(parsed.hostname) is None:
            domain(parsed.hostname.lower())
        if ";" in unquote(parsed.query):
            deny("url_query")
        if any(k.lower() in ("password", "client_secret", "access_token", "id_token")
               for k, _ in parse_qsl(parsed.query, keep_blank_values=True)):
            deny("url_secret_query")
    except IdentityValidationError:
        raise
    except (ValueError, UnicodeError):
        deny("url")
    return parsed


def origin(value, private_networks=()):
    parsed = https(value, query=False)
    if parsed.path or parsed.port is None:
        deny("origin")
    host = parsed.hostname
    address = literal_address(host)
    if address is not None:
        if member(address, PRIVATE_NETWORKS):
            if not member(address, tuple(map(ip_network, private_networks))):
                deny("origin_private_network")
        elif member(address, EXCLUDED_NETWORKS) or (address.version == 6 and address not in NATIVE_IPV6):
            deny("origin_literal")
        host = "[" + str(address) + "]" if address.version == 6 else str(address)
    else:
        domain(host)
    if value != "https://" + host + ":" + str(parsed.port):
        deny("origin")


def endpoint_origin(value):
    parsed = https(value)
    host = parsed.hostname
    address = literal_address(host)
    if address is not None:
        host = "[" + str(address) + "]" if address.version == 6 else str(address)
    else:
        host = idna.encode(host, uts46=True, transitional=False, std3_rules=True).decode("ascii").lower()
    return "https://" + host + ":" + str(parsed.port or 443)


def private_network(value):
    text(value, 64)
    try:
        net = ip_network(value, strict=True)
    except ValueError:
        deny("private_network")
    if str(net) != value or not any(net.version == a.version and net.subnet_of(a) for a in PRIVATE_NETWORKS):
        deny("private_network")


def token_issuer(value):
    text(value, 2048)
    if not value.isascii():
        deny("token_issuer")
    if value.startswith("https://"):
        https(value, query=False)
    else:
        domain(value)


def tree_budget(data, internal=False):
    """Mapping boundary only, not an upstream JSON-byte decoder/admission gate."""
    def walk(item, depth):
        if depth > 16:
            deny("depth")
        if type(item) is dict:
            if len(item) > 64 or any(type(k) is not str or len(k) > 128 for k in item):
                deny("tree")
            for child in item.values():
                walk(child, depth + 1)
        elif type(item) is list or (internal and type(item) is tuple):
            if len(item) > 512:
                deny("capacity")
            for child in item:
                walk(child, depth + 1)
        elif item is None:
            return
        elif type(item) is str:
            text(item, 4096)
        elif type(item) is int:
            integer(item)
        else:
            deny("tree")
    walk(data, 0)
    try:
        encoded = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (ValueError, UnicodeError):
        deny("tree")
    if len(encoded) > 2 * 1024 * 1024:
        deny("bytes")
