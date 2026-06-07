#!/usr/bin/env python
"""pingood - Network connectivity checker. See README.md for usage."""

from __future__ import annotations

import argparse
import os
import platform
import random
import re
import socket
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import NamedTuple

# =========================================================================== #
# CONFIGURATION — edit this section to customize `all` checks
# =========================================================================== #

# Ping / Traceroute target for `all`
ALL_PING_TARGET: str = "8.8.8.8"


class DnsCheck(NamedTuple):
    domain: str
    server: str | None = None   # None → system resolver
    qtype: str = "A"            # "A" or "AAAA"


class HttpCheck(NamedTuple):
    url: str


# DNS checks run by `all` (add / remove / reorder freely)
ALL_DNS_CHECKS: list[DnsCheck] = [
    DnsCheck("google.com"),                        # system resolver
    DnsCheck("google.com", "8.8.8.8"),             # via Google Public DNS
    DnsCheck("yahoo.com",  "1.1.1.1"),             # via Cloudflare DNS
]

# HTTP checks run by `all` (add / remove / reorder freely)
ALL_HTTP_CHECKS: list[HttpCheck] = [
    HttpCheck("https://ipv4.google.com"),
    HttpCheck("https://ipv6.google.com"),
]

# =========================================================================== #
# Constants
# =========================================================================== #

OS_NAME: str = platform.system()  # 'Darwin' / 'Linux' / 'Windows'
IS_MAC: bool = OS_NAME == "Darwin"
IS_LINUX: bool = OS_NAME == "Linux"
IS_WINDOWS: bool = OS_NAME == "Windows"

DEFAULT_PING_COUNT: int = 4
DEFAULT_TIMEOUT_SEC: int = 5
DNS_PORT: int = 53
HTTP_TIMEOUT_SEC: int = 10

DNS_TYPE_A: int = 1
DNS_TYPE_AAAA: int = 28
DNS_TYPE_CNAME: int = 5
DNS_TYPE_NAMES: dict[int, str] = {
    DNS_TYPE_A: "A",
    DNS_TYPE_AAAA: "AAAA",
    DNS_TYPE_CNAME: "CNAME",
}

_USE_COLOR: bool = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None


# --------------------------------------------------------------------------- #
# Output helpers
# --------------------------------------------------------------------------- #


def _c(text: str, code: str) -> str:
    if not _USE_COLOR:
        return text
    return f"\033[{code}m{text}\033[0m"


def bold(t: str) -> str:
    return _c(t, "1")


def green(t: str) -> str:
    return _c(t, "32")


def red(t: str) -> str:
    return _c(t, "31")


def yellow(t: str) -> str:
    return _c(t, "33")


def cyan(t: str) -> str:
    return _c(t, "36")


def section(title: str) -> None:
    print()
    print(bold(cyan(f"== {title} ==")))


def ok(msg: str) -> None:
    print(f"{green('[OK]')} {msg}")


def fail(msg: str) -> None:
    print(f"{red('[NG]')} {msg}")


def info(msg: str) -> None:
    print(f"{yellow('[..]')} {msg}")


# --------------------------------------------------------------------------- #
# Subprocess helper
# --------------------------------------------------------------------------- #


def run_command(cmd: list[str], timeout: int = 30) -> tuple[int, str, str]:
    """Run a command and return (returncode, stdout, stderr)."""
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except FileNotFoundError:
        return 127, "", f"command not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"command timed out after {timeout}s: {' '.join(cmd)}"


# --------------------------------------------------------------------------- #
# IP address retrieval
# --------------------------------------------------------------------------- #


def is_ipv6(addr: str) -> bool:
    """Return True if addr looks like an IPv6 address."""
    return ":" in addr


def get_interface_ip(interface: str) -> str | None:
    """Return the IPv4 address of the given interface, or None."""
    if IS_WINDOWS:
        return _get_ip_windows(interface)
    return _get_ip_unix(interface)


def get_interface_ip6(interface: str) -> str | None:
    """Return the global/link-local IPv6 address of the given interface, or None."""
    if IS_WINDOWS:
        return _get_ip6_windows(interface)
    return _get_ip6_unix(interface)


def _get_ip_unix(interface: str) -> str | None:
    # Try ifconfig first (macOS default / most Linux)
    code, out, _ = run_command(["ifconfig", interface])
    if code == 0:
        match = re.search(r"inet (?:addr:)?(\d+\.\d+\.\d+\.\d+)", out)
        if match:
            return match.group(1)

    # Fall back to `ip` command (modern Linux)
    code, out, _ = run_command(["ip", "-4", "addr", "show", "dev", interface])
    if code == 0:
        match = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", out)
        if match:
            return match.group(1)
    return None


def _get_ip6_unix(interface: str) -> str | None:
    # Try ifconfig first — prefer global unicast (2xxx/3xxx) over link-local (fe80)
    code, out, _ = run_command(["ifconfig", interface])
    if code == 0:
        addrs = re.findall(r"inet6 (?:addr: )?([0-9a-fA-F:]+)(?:%\S+)?", out)
        global_addrs = [a for a in addrs if not a.lower().startswith("fe80")]
        if global_addrs:
            return global_addrs[0]
        if addrs:
            return addrs[0].split("%")[0]

    # Fall back to `ip` command (modern Linux)
    code, out, _ = run_command(["ip", "-6", "addr", "show", "dev", interface])
    if code == 0:
        addrs = re.findall(r"inet6 ([0-9a-fA-F:]+)(?:%\S+)?", out)
        global_addrs = [a for a in addrs if not a.lower().startswith("fe80")]
        if global_addrs:
            return global_addrs[0]
        if addrs:
            return addrs[0].split("%")[0]
    return None


def _get_ip_windows(interface: str) -> str | None:
    code, out, _ = run_command(["ipconfig"])
    if code != 0:
        return None
    blocks = re.split(r"\r?\n\r?\n", out)
    for block in blocks:
        if interface.lower() in block.lower():
            match = re.search(r"IPv4.*?(\d+\.\d+\.\d+\.\d+)", block)
            if match:
                return match.group(1)
    return None


def _get_ip6_windows(interface: str) -> str | None:
    code, out, _ = run_command(["ipconfig"])
    if code != 0:
        return None
    blocks = re.split(r"\r?\n\r?\n", out)
    for block in blocks:
        if interface.lower() in block.lower():
            # Prefer global IPv6 (not link-local fe80)
            addrs = re.findall(r"IPv6.*?([0-9a-fA-F:]{4,}[0-9a-fA-F])", block)
            global_addrs = [a for a in addrs if not a.lower().startswith("fe80")]
            if global_addrs:
                return global_addrs[0]
            if addrs:
                return addrs[0]
    return None


# --------------------------------------------------------------------------- #
# Default gateway retrieval
# --------------------------------------------------------------------------- #


def get_default_gateway(interface: str) -> str | None:
    """Return the IPv4 default gateway for the given interface, or None."""
    if IS_MAC:
        return _get_gateway_mac(interface)
    if IS_LINUX:
        return _get_gateway_linux(interface)
    if IS_WINDOWS:
        return _get_gateway_windows(interface)
    return None


def get_default_gateway6(interface: str) -> str | None:
    """Return the IPv6 default gateway for the given interface, or None."""
    if IS_MAC:
        return _get_gateway6_mac(interface)
    if IS_LINUX:
        return _get_gateway6_linux(interface)
    if IS_WINDOWS:
        return _get_gateway6_windows(interface)
    return None


def _get_gateway_mac(interface: str) -> str | None:
    code, out, _ = run_command(
        ["route", "-n", "get", "-ifscope", interface, "default"]
    )
    if code == 0:
        match = re.search(r"gateway:\s*(\d+\.\d+\.\d+\.\d+)", out)
        if match:
            return match.group(1)

    # Fallback: interface-unscoped default route (accept only if interface matches)
    code, out, _ = run_command(["route", "-n", "get", "default"])
    if code == 0:
        gw = re.search(r"gateway:\s*(\d+\.\d+\.\d+\.\d+)", out)
        dev = re.search(r"interface:\s*(\S+)", out)
        if gw and (dev is None or dev.group(1) == interface):
            return gw.group(1)
    return None


def _get_gateway6_mac(interface: str) -> str | None:
    code, out, _ = run_command(
        ["route", "-n", "get", "-ifscope", interface, "-inet6", "default"]
    )
    if code == 0:
        match = re.search(r"gateway:\s*([0-9a-fA-F:%]+)", out)
        if match:
            return match.group(1).split("%")[0]

    code, out, _ = run_command(["route", "-n", "get", "-inet6", "default"])
    if code == 0:
        gw = re.search(r"gateway:\s*([0-9a-fA-F:%]+)", out)
        dev = re.search(r"interface:\s*(\S+)", out)
        if gw and (dev is None or dev.group(1) == interface):
            return gw.group(1).split("%")[0]
    return None


def _get_gateway_linux(interface: str) -> str | None:
    code, out, _ = run_command(["ip", "route", "show", "default"])
    if code == 0:
        for line in out.splitlines():
            match = re.search(
                r"default via (\d+\.\d+\.\d+\.\d+).*dev (\S+)", line
            )
            if match and match.group(2) == interface:
                return match.group(1)

    # Fallback: route -n
    code, out, _ = run_command(["route", "-n"])
    if code == 0:
        for line in out.splitlines():
            cols = line.split()
            if len(cols) >= 8 and cols[0] == "0.0.0.0" and cols[7] == interface:
                return cols[1]
    return None


def _get_gateway6_linux(interface: str) -> str | None:
    code, out, _ = run_command(["ip", "-6", "route", "show", "default"])
    if code == 0:
        for line in out.splitlines():
            match = re.search(r"default via ([0-9a-fA-F:]+).*dev (\S+)", line)
            if match and match.group(2) == interface:
                return match.group(1)
    return None


def _get_gateway_windows(interface: str) -> str | None:
    code, out, _ = run_command(["ipconfig"])
    if code != 0:
        return None
    blocks = re.split(r"\r?\n\r?\n", out)
    for block in blocks:
        if interface.lower() in block.lower():
            match = re.search(
                r"Default Gateway.*?(\d+\.\d+\.\d+\.\d+)", block, re.DOTALL
            )
            if match:
                return match.group(1)
    return None


def _get_gateway6_windows(interface: str) -> str | None:
    code, out, _ = run_command(["ipconfig"])
    if code != 0:
        return None
    blocks = re.split(r"\r?\n\r?\n", out)
    for block in blocks:
        if interface.lower() in block.lower():
            match = re.search(
                r"Default Gateway.*?([0-9a-fA-F]{1,4}:[0-9a-fA-F:]+)", block, re.DOTALL
            )
            if match:
                return match.group(1)
    return None


# --------------------------------------------------------------------------- #
# Ping
# --------------------------------------------------------------------------- #


def build_ping_command(
    target: str,
    count: int,
    source_ip: str | None,
    interface: str | None,
) -> list[str]:
    """Build a platform-appropriate ping command (IPv4 or IPv6)."""
    v6 = is_ipv6(target)

    if IS_WINDOWS:
        # Windows ping handles both v4/v6 automatically; -6 forces IPv6
        cmd = ["ping", "-n", str(count)]
        if v6:
            cmd.append("-6")
        if source_ip:
            cmd += ["-S", source_ip]
        cmd.append(target)
        return cmd

    if IS_MAC:
        # macOS: ping6 for IPv6, ping for IPv4
        cmd = ["ping6" if v6 else "ping", "-c", str(count)]
        if source_ip and not v6:
            cmd += ["-S", source_ip]
        elif interface:
            cmd += ["-I" if v6 else "-b", interface]
        cmd.append(target)
        return cmd

    # Linux: ping -6 for IPv6
    cmd = ["ping", "-c", str(count)]
    if v6:
        cmd.append("-6")
    if interface:
        cmd += ["-I", interface]
    elif source_ip:
        cmd += ["-I", source_ip]
    cmd.append(target)
    return cmd


def do_ping(
    target: str,
    count: int = DEFAULT_PING_COUNT,
    source_ip: str | None = None,
    interface: str | None = None,
) -> bool:
    """Run ping and display results. Returns True if reachable."""
    cmd = build_ping_command(target, count, source_ip, interface)
    info(f"Running: {' '.join(cmd)}")
    timeout = count * DEFAULT_TIMEOUT_SEC + 10
    code, out, err = run_command(cmd, timeout=timeout)
    output = (out + err).strip()
    if output:
        print(output)
    if code == 0:
        ok(f"Reached {target}")
        return True
    fail(f"Could not reach {target} (exit={code})")
    return False


# --------------------------------------------------------------------------- #
# Traceroute
# --------------------------------------------------------------------------- #


def _mtr_available() -> bool:
    code, _, _ = run_command(["mtr", "--version"])
    return code == 0


def build_traceroute_command(
    target: str,
    source_ip: str | None,
    interface: str | None,
) -> list[str]:
    """Build a traceroute command. Prefers mtr when available (IPv4 and IPv6)."""
    v6 = is_ipv6(target)

    # mtr: faster and more informative; use --report for non-interactive output
    if not IS_WINDOWS and _mtr_available():
        cmd = ["mtr", "--report", "--report-cycles", "5", "--no-dns"]
        if v6:
            cmd.append("-6")
        if interface:
            cmd += ["--interface", interface]
        cmd.append(target)
        return cmd

    if IS_WINDOWS:
        # tracert handles both v4/v6 automatically
        return ["tracert", "-d", target]

    if IS_MAC:
        cmd = ["traceroute6" if v6 else "traceroute", "-n"]
        if source_ip and not v6:
            cmd += ["-s", source_ip]
        elif interface:
            cmd += ["-i", interface]
        cmd.append(target)
        return cmd

    # Linux
    cmd = ["traceroute", "-n"]
    if v6:
        cmd.append("-6")
    if interface:
        cmd += ["-i", interface]
    elif source_ip:
        cmd += ["-s", source_ip]
    cmd.append(target)
    return cmd


def do_traceroute(
    target: str,
    source_ip: str | None = None,
    interface: str | None = None,
) -> bool:
    """Run traceroute (or mtr if available) and display results.

    If mtr fails with a permission error, falls back to traceroute.
    """
    cmd = build_traceroute_command(target, source_ip, interface)
    info(f"Running: {' '.join(cmd)}")
    code, out, err = run_command(cmd, timeout=120)

    # mtr requires raw sockets (needs root/sudo on some systems); fall back gracefully
    if code != 0 and cmd[0] == "mtr" and (
        "socket" in err.lower() or "permission" in err.lower() or "Invalid argument" in err
    ):
        info("mtr requires elevated privileges — falling back to traceroute")
        v6 = is_ipv6(target)
        if IS_MAC:
            fb_cmd = ["traceroute6" if v6 else "traceroute", "-n"]
            if interface:
                fb_cmd += ["-i", interface]
            fb_cmd.append(target)
        elif IS_WINDOWS:
            fb_cmd = ["tracert", "-d", target]
        else:
            fb_cmd = ["traceroute", "-n"]
            if v6:
                fb_cmd.append("-6")
            if interface:
                fb_cmd += ["-i", interface]
            fb_cmd.append(target)
        info(f"Running: {' '.join(fb_cmd)}")
        code, out, err = run_command(fb_cmd, timeout=120)

    output = (out + err).strip()
    if output:
        print(output)
    if code == 0:
        ok(f"Traceroute to {target} completed")
        return True
    fail(f"Traceroute to {target} failed (exit={code})")
    return False


# --------------------------------------------------------------------------- #
# DNS resolution (stdlib only, supports custom DNS server)
# --------------------------------------------------------------------------- #


def _encode_dns_name(domain: str) -> bytes:
    """Encode a domain name into DNS wire format (length-prefixed labels)."""
    parts = domain.rstrip(".").split(".")
    encoded = b"".join(
        bytes([len(label)]) + label.encode("ascii") for label in parts
    )
    return encoded + b"\x00"


def _read_dns_name(data: bytes, offset: int) -> tuple[str, int]:
    """Read a DNS name from a response packet (handles compression pointers).

    Returns (name, next_offset).
    """
    labels: list[str] = []
    jumped = False
    next_offset = offset
    pos = offset
    for _ in range(128):  # guard against infinite loops
        if pos >= len(data):
            break
        length = data[pos]
        if length == 0:
            pos += 1
            if not jumped:
                next_offset = pos
            break
        if length & 0xC0 == 0xC0:
            # Compression pointer (2 bytes)
            pointer = ((length & 0x3F) << 8) | data[pos + 1]
            if not jumped:
                next_offset = pos + 2
            pos = pointer
            jumped = True
            continue
        labels.append(data[pos + 1 : pos + 1 + length].decode("ascii", "replace"))
        pos += 1 + length
    return ".".join(labels), next_offset


def _parse_dns_rdata(rtype: int, data: bytes, rdata_off: int, rdlength: int) -> str:
    """Convert RDATA bytes to a human-readable string."""
    rdata = data[rdata_off : rdata_off + rdlength]
    if rtype == DNS_TYPE_A and rdlength == 4:
        return socket.inet_ntoa(rdata)
    if rtype == DNS_TYPE_AAAA and rdlength == 16:
        return socket.inet_ntop(socket.AF_INET6, rdata)
    if rtype == DNS_TYPE_CNAME:
        name, _ = _read_dns_name(data, rdata_off)
        return name
    return rdata.hex()


def dns_resolve(
    domain: str,
    server: str | None = None,
    qtype: int = DNS_TYPE_A,
    timeout: int = DEFAULT_TIMEOUT_SEC,
) -> list[tuple[str, str]]:
    """Query DNS and return answer records as [(type_name, value), ...].

    Uses the system resolver when server is None; otherwise sends a raw UDP
    query directly to the specified server.
    """
    if server is None:
        return _dns_resolve_system(domain, qtype)
    return _dns_resolve_server(domain, server, qtype, timeout)


def _dns_resolve_system(domain: str, qtype: int) -> list[tuple[str, str]]:
    family = socket.AF_INET6 if qtype == DNS_TYPE_AAAA else socket.AF_INET
    results: list[tuple[str, str]] = []
    infos = socket.getaddrinfo(domain, None, family)
    seen: set[str] = set()
    for item in infos:
        addr = item[4][0]
        if addr not in seen:
            seen.add(addr)
            results.append((DNS_TYPE_NAMES.get(qtype, str(qtype)), addr))
    return results


def _dns_resolve_server(
    domain: str, server: str, qtype: int, timeout: int
) -> list[tuple[str, str]]:
    transaction_id = random.randint(0, 0xFFFF)
    flags = 0x0100  # standard query, recursion desired
    hdr = struct.pack(">HHHHHH", transaction_id, flags, 1, 0, 0, 0)
    question = _encode_dns_name(domain) + struct.pack(">HH", qtype, 1)
    query = hdr + question

    family = socket.AF_INET6 if ":" in server else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        sock.sendto(query, (server, DNS_PORT))
        response, _ = sock.recvfrom(4096)
    return _parse_dns_response(response)


def _parse_dns_response(data: bytes) -> list[tuple[str, str]]:
    if len(data) < 12:
        return []
    _, _, _, ancount, _, _ = struct.unpack(">HHHHHH", data[:12])

    # Skip question section
    offset = 12
    _, offset = _read_dns_name(data, offset)
    offset += 4  # QTYPE + QCLASS

    results: list[tuple[str, str]] = []
    for _ in range(ancount):
        if offset >= len(data):
            break
        _, offset = _read_dns_name(data, offset)
        if offset + 10 > len(data):
            break
        rtype, _rclass, _ttl, rdlength = struct.unpack(
            ">HHIH", data[offset : offset + 10]
        )
        offset += 10
        value = _parse_dns_rdata(rtype, data, offset, rdlength)
        results.append((DNS_TYPE_NAMES.get(rtype, str(rtype)), value))
        offset += rdlength
    return results


def do_dns(
    domain: str,
    server: str | None = None,
    qtype: int = DNS_TYPE_A,
) -> bool:
    """Perform DNS resolution and display the results."""
    server_label = server if server else "system default"
    type_label = DNS_TYPE_NAMES.get(qtype, str(qtype))
    info(f"Resolving {domain} ({type_label}) via {server_label}")
    start = time.perf_counter()
    try:
        records = dns_resolve(domain, server, qtype)
    except socket.timeout:
        fail(f"DNS query timed out (server: {server_label})")
        return False
    except (socket.gaierror, OSError) as exc:
        fail(f"DNS resolution failed: {exc}")
        return False
    elapsed_ms = (time.perf_counter() - start) * 1000

    if not records:
        fail(f"No records found for {domain} ({elapsed_ms:.1f} ms)")
        return False
    for rtype, value in records:
        print(f"  {rtype:<6} {value}")
    ok(f"{len(records)} record(s) retrieved ({elapsed_ms:.1f} ms)")
    return True


# --------------------------------------------------------------------------- #
# HTTP connectivity check
# --------------------------------------------------------------------------- #


def do_http(url: str, timeout: int = HTTP_TIMEOUT_SEC) -> bool:
    """Connect to a URL via HTTP and display status and response time."""
    if not re.match(r"^https?://", url, re.IGNORECASE):
        url = "http://" + url
    info(f"Connecting: {url}")
    request = urllib.request.Request(
        url,
        method="GET",
        headers={"User-Agent": "pingood/1.0"},
    )
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            status = resp.status
            reason = resp.reason
            final_url = resp.geturl()
            content_type = resp.headers.get("Content-Type", "-")
            resp.read(1024)  # read a small chunk to confirm connectivity
    except urllib.error.HTTPError as exc:
        # An HTTP error response (4xx/5xx) still means the connection succeeded
        elapsed_ms = (time.perf_counter() - start) * 1000
        print(f"  Status       : {exc.code} {exc.reason}")
        ok(f"Connection established (HTTP {exc.code}) ({elapsed_ms:.1f} ms)")
        return True
    except urllib.error.URLError as exc:
        fail(f"Connection failed: {exc.reason}")
        return False
    except (socket.timeout, TimeoutError):
        fail(f"Connection timed out ({timeout}s)")
        return False
    except (OSError, ValueError) as exc:
        fail(f"Connection failed: {exc}")
        return False

    elapsed_ms = (time.perf_counter() - start) * 1000
    print(f"  Status       : {status} {reason}")
    print(f"  Final URL    : {final_url}")
    print(f"  Content-Type : {content_type}")
    ok(f"Connection established (HTTP {status}) ({elapsed_ms:.1f} ms)")
    return 200 <= status < 400


# --------------------------------------------------------------------------- #
# High-level operations
# --------------------------------------------------------------------------- #


def show_ip(interface: str) -> str | None:
    """Retrieve and display the IPv4 and IPv6 addresses of an interface.

    Returns the IPv4 address when available, otherwise the IPv6 address,
    so that callers treat IPv6-only interfaces as a success.
    """
    ip = get_interface_ip(interface)
    ip6 = get_interface_ip6(interface)
    if ip:
        ok(f"IPv4 address of {interface}: {bold(ip)}")
    else:
        (info if ip6 else fail)(f"IPv4 address of {interface}: not found")
    if ip6:
        ok(f"IPv6 address of {interface}: {bold(ip6)}")
    else:
        info(f"No IPv6 address found for {interface}")
    return ip or ip6


def show_gateway(interface: str) -> str | None:
    """Retrieve and display the default gateways (v4 and v6) of an interface.

    Returns the IPv4 gateway when available, otherwise the IPv6 gateway,
    so that callers treat IPv6-only interfaces as a success.
    """
    gw = get_default_gateway(interface)
    gw6 = get_default_gateway6(interface)
    if gw:
        ok(f"IPv4 gateway of {interface}: {bold(gw)}")
    else:
        (info if gw6 else fail)(f"IPv4 gateway of {interface}: not found")
    if gw6:
        ok(f"IPv6 gateway of {interface}: {bold(gw6)}")
    else:
        info(f"No IPv6 gateway found for {interface}")
    return gw or gw6


def ping_gateway(interface: str) -> bool:
    """Ping the default gateway (IPv4 preferred, IPv6 fallback)."""
    gw = get_default_gateway(interface)
    gw6 = get_default_gateway6(interface)
    if gw:
        return do_ping(gw, source_ip=get_interface_ip(interface), interface=interface)
    if gw6:
        info("No IPv4 gateway — pinging IPv6 gateway instead")
        return do_ping(gw6, interface=interface)
    fail(f"Could not get any default gateway for {interface}")
    return False


def run_all(args: argparse.Namespace) -> int:
    """Run all connectivity checks defined in the CONFIGURATION section."""
    interface = args.interface
    results: list[tuple[str, bool]] = []

    section(f"Interface Info ({interface})")
    ip = get_interface_ip(interface)
    ip6 = get_interface_ip6(interface)
    gw = get_default_gateway(interface)
    gw6 = get_default_gateway6(interface)

    if ip:
        ok(f"IPv4 address : {bold(ip)}")
    else:
        (info if ip6 else fail)("IPv4 address : not found")
    if ip6:
        ok(f"IPv6 address : {bold(ip6)}")
    else:
        info("IPv6 address : not found")
    if gw:
        ok(f"IPv4 gateway : {bold(gw)}")
    else:
        (info if gw6 else fail)("IPv4 gateway : not found")
    if gw6:
        ok(f"IPv6 gateway : {bold(gw6)}")
    else:
        info("IPv6 gateway : not found")

    section("Ping Default Gateway")
    if gw:
        results.append(("ping-gateway", do_ping(gw, source_ip=ip, interface=interface)))
    elif gw6:
        info("No IPv4 gateway — pinging IPv6 gateway instead")
        results.append(("ping-gateway", do_ping(gw6, interface=interface)))
    else:
        fail("No gateway found — skipping")
        results.append(("ping-gateway", False))

    target = args.target or ALL_PING_TARGET
    section(f"Ping Target ({target})")
    results.append(("ping-target", do_ping(target, source_ip=ip, interface=interface)))

    section(f"Traceroute to Target ({target})")
    results.append(("traceroute", do_traceroute(target, source_ip=ip, interface=interface)))

    for chk in ALL_DNS_CHECKS:
        qtype = DNS_TYPE_AAAA if chk.qtype == "AAAA" else DNS_TYPE_A
        server_label = chk.server if chk.server else "system"
        label = f"dns  {chk.domain} via {server_label}"
        section(f"DNS Resolution  {chk.domain}  (server: {server_label})")
        results.append((label, do_dns(chk.domain, chk.server, qtype)))

    for chk in ALL_HTTP_CHECKS:
        section(f"HTTP Connection  {chk.url}")
        results.append((f"http {chk.url}", do_http(chk.url)))

    section("Summary")
    all_ok = True
    for name, success in results:
        mark = green("OK") if success else red("NG")
        print(f"  [{mark}] {name}")
        all_ok = all_ok and success
    return 0 if all_ok else 1


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pingood",
        description="Network connectivity checker (single file, no dependencies)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_ip = sub.add_parser("ip", help="Get IP address of an interface")
    p_ip.add_argument("-i", "--interface", required=True, help="Interface name")

    p_gw = sub.add_parser("gateway", help="Get default gateway of an interface")
    p_gw.add_argument("-i", "--interface", required=True, help="Interface name")

    p_pgw = sub.add_parser("ping-gw", help="Ping the default gateway")
    p_pgw.add_argument("-i", "--interface", required=True, help="Interface name")

    p_ping = sub.add_parser("ping", help="Ping a specific IP / host")
    p_ping.add_argument("target", help="Destination IP or hostname")
    p_ping.add_argument("-i", "--interface", help="Source interface name")
    p_ping.add_argument(
        "-c", "--count", type=int, default=DEFAULT_PING_COUNT, help="Packet count"
    )

    p_trace = sub.add_parser("trace", help="Traceroute to a specific IP / host")
    p_trace.add_argument("target", help="Destination IP or hostname")
    p_trace.add_argument("-i", "--interface", help="Source interface name")

    p_dns = sub.add_parser("dns", help="DNS resolution for a domain")
    p_dns.add_argument("domain", help="Domain to resolve")
    p_dns.add_argument("--server", "--dns", dest="server", help="DNS server to query")
    p_dns.add_argument(
        "--type",
        choices=["A", "AAAA"],
        default="A",
        help="Record type (default: A)",
    )

    p_http = sub.add_parser("http", help="HTTP connectivity check for a URL")
    p_http.add_argument("url", help="Target URL")

    p_all = sub.add_parser(
        "all",
        help="Run all checks in sequence (DNS/HTTP targets defined in the file)",
    )
    p_all.add_argument("-i", "--interface", required=True, help="Interface name")
    p_all.add_argument(
        "--target",
        default=None,
        help=f"Ping / traceroute target (default: ALL_PING_TARGET = {ALL_PING_TARGET!r})",
    )

    return parser


def dispatch(args: argparse.Namespace) -> int:
    if args.command == "ip":
        return 0 if show_ip(args.interface) else 1

    if args.command == "gateway":
        return 0 if show_gateway(args.interface) else 1

    if args.command == "ping-gw":
        return 0 if ping_gateway(args.interface) else 1

    if args.command == "ping":
        source_ip = get_interface_ip(args.interface) if args.interface else None
        return 0 if do_ping(
            args.target, args.count, source_ip, args.interface
        ) else 1

    if args.command == "trace":
        source_ip = get_interface_ip(args.interface) if args.interface else None
        return 0 if do_traceroute(args.target, source_ip, args.interface) else 1

    if args.command == "dns":
        qtype = DNS_TYPE_AAAA if args.type == "AAAA" else DNS_TYPE_A
        return 0 if do_dns(args.domain, args.server, qtype) else 1

    if args.command == "http":
        return 0 if do_http(args.url) else 1

    if args.command == "all":
        return run_all(args)

    return 2


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return dispatch(args)
    except KeyboardInterrupt:
        print()
        fail("Interrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
