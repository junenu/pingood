# pingood

Network connectivity checker for PC use.

Single-file, no external dependencies (stdlib only).
Easy to share across machines — just copy the file and run.

## Features

- Get IP address of a network interface
- Get default gateway of a network interface
- Ping the default gateway
- Ping a specific IP / host
- Traceroute to a specific IP / host
- DNS resolution for a domain (with optional DNS server)
- HTTP connectivity check for a URL

## Requirements

Python 3.7+

## Usage

```
python pingood.py ip -i en0
python pingood.py gateway -i en0
python pingood.py ping-gw -i en0
python pingood.py ping 8.8.8.8
python pingood.py trace 8.8.8.8
python pingood.py dns example.com --server 8.8.8.8
python pingood.py http https://example.com
python pingood.py all -i en0 --target 8.8.8.8 \
    --domain example.com --dns 8.8.8.8 --url https://example.com
```

## Subcommands

| Command | Description |
|---------|-------------|
| `ip -i <IF>` | Get IP address of an interface |
| `gateway -i <IF>` | Get default gateway of an interface |
| `ping-gw -i <IF>` | Ping the default gateway |
| `ping <target> [-i <IF>]` | Ping a specific IP / host |
| `trace <target> [-i <IF>]` | Traceroute to a specific IP / host |
| `dns <domain> [--server <DNS>]` | DNS resolution (A or AAAA) |
| `http <url>` | HTTP connectivity check |
| `all -i <IF> [options]` | Run all checks in sequence |

## Platform Support

macOS, Linux, and Windows are supported.
