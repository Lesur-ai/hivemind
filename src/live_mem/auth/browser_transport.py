"""Browser transport boundary: only explicit immediate proxies attest TLS."""

import ipaddress
from ..core.control_errors import ControlError


def header(scope, name, *, required=False):
    values = [v for k, v in scope.get("headers", ()) if k == name]
    if len(values) > 1 or (required and not values):
        raise ControlError("control_input")
    return values[0] if values else None


def secure(scope):
    forwarded = header(scope, b"x-forwarded-proto")
    if forwarded is None:
        return scope.get("scheme") == "https"
    # Some ASGI launchers rewrite scheme before application middleware. A
    # forwarded header still needs explicit peer trust even on such a scope.
    from ..config import get_settings

    peer = scope.get("client")
    try:
        address = ipaddress.ip_address(peer[0]) if peer else None
        trusted = address is not None and any(
            address in ipaddress.ip_network(n, strict=False)
            for n in get_settings().auth_browser_trusted_proxies
        )
    except ValueError:
        raise ControlError("control_input") from None
    if not trusted or forwarded != b"https":
        raise ControlError("control_input")
    return True


def origin(scope, *, required=True):
    if not secure(scope):
        raise ControlError("control_authority")
    host = header(scope, b"host", required=True)
    try:
        host.decode("ascii")
        if not host or any(
            c in host
            for c in (b"/", b"\\", b"@", b" ", b"\t", b"\r", b"\n", b",", b"#", b"?")
        ):
            raise ValueError
    except ValueError, UnicodeError:
        raise ControlError("control_input") from None
    expected = b"https://" + host
    actual = header(scope, b"origin", required=required)
    if actual is not None and actual != expected:
        raise ControlError("control_authority")
    return expected.decode()


def cookie(scope, name, *, required=True):
    values = []
    for k, v in scope.get("headers", ()):
        if k != b"cookie":
            continue
        for pair in v.decode("ascii").split(";"):
            key, separator, value = pair.strip().partition("=")
            if key == name and separator:
                values.append(value)
    if len(values) > 1 or required and len(values) != 1:
        raise ControlError("control_input")
    return values[0] if values else None
