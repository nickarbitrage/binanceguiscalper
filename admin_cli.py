#!/usr/bin/env python3
"""rascor admin CLI — generate/list/ban codes on the Cloudflare Worker.

Usage:
    python admin_cli.py gen-daily    10000 --out daily_codes.csv
    python admin_cli.py gen-lifetime  1000 --out lifetime_codes.csv
    python admin_cli.py gen-unban     1000 --out unban_codes.csv
    python admin_cli.py list-active
    python admin_cli.py list --type=daily --status=active
    python admin_cli.py ban   D-XXXX-XXXX-XXXX-XXXX-XXXX
    python admin_cli.py allow-vm D-XXXX-XXXX-XXXX-XXXX-XXXX --on
    python admin_cli.py clear-bans D-XXXX-XXXX-XXXX-XXXX-XXXX
    python admin_cli.py stats

Configuration (one-time):

    Create a file `.admin.env` next to admin_cli.py:

        SERVER=https://rascor-license.<your-name>.workers.dev
        TOKEN=<your ADMIN_TOKEN from `wrangler secret put`>

    OR export the env vars `RASCOR_LICENSE_SERVER` and `RASCOR_ADMIN_TOKEN`.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib import error as urlerror
from urllib import request


def load_env() -> tuple[str, str]:
    server = os.environ.get("RASCOR_LICENSE_SERVER", "").rstrip("/")
    token = os.environ.get("RASCOR_ADMIN_TOKEN", "")
    env_file = Path(__file__).parent / ".admin.env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k == "SERVER" and not server:
                server = v.rstrip("/")
            elif k == "TOKEN" and not token:
                token = v
    if not server or not token:
        sys.exit(
            "ERROR: missing SERVER and/or TOKEN.\n"
            "Create a .admin.env file with SERVER=https://...workers.dev and "
            "TOKEN=<your ADMIN_TOKEN>, or set env vars RASCOR_LICENSE_SERVER "
            "and RASCOR_ADMIN_TOKEN."
        )
    return server, token


def call(server: str, token: str, method: str, path: str,
         body: dict[str, Any] | None = None) -> dict[str, Any]:
    url = server + path
    data = None
    headers = {"Authorization": f"Bearer {token}"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = request.Request(url, data=data, method=method, headers=headers)
    try:
        with request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urlerror.HTTPError as e:
        try:
            err_body = json.loads(e.read().decode("utf-8"))
        except Exception:
            err_body = {"error": "http_error", "status": e.code}
        sys.exit(f"HTTP {e.code}: {err_body}")
    except urlerror.URLError as e:
        sys.exit(f"network error: {e}")


def cmd_generate(args: argparse.Namespace, server: str, token: str) -> None:
    body = {"type": args.type, "count": args.count}
    if args.note:
        body["note"] = args.note
    out_path: str = args.out or f"{args.type}_codes.csv"
    # Worker handles up to 50k per request; chunk further if user asks for
    # something huge.
    CHUNK = 5000
    all_codes: list[str] = []
    remaining = args.count
    while remaining > 0:
        n = min(CHUNK, remaining)
        print(f"requesting {n} codes...", flush=True)
        result = call(server, token, "POST", "/admin/codes/generate",
                      {**body, "count": n})
        if not result.get("ok"):
            sys.exit(f"server error: {result}")
        all_codes.extend(result["codes"])
        remaining -= n
    timestamp = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["code", "type", "generated_at_utc"])
        for c in all_codes:
            w.writerow([c, args.type, timestamp])
    print(f"\nOK: generated {len(all_codes)} {args.type} codes → {out_path}")


def cmd_list(args: argparse.Namespace, server: str, token: str) -> None:
    qs: list[str] = []
    if args.type:
        qs.append(f"type={args.type}")
    if args.status:
        qs.append(f"status={args.status}")
    if args.limit:
        qs.append(f"limit={args.limit}")
    suffix = ("?" + "&".join(qs)) if qs else ""
    result = call(server, token, "GET", f"/admin/codes/list{suffix}")
    rows = result.get("rows", [])
    if not rows:
        print("(no rows)")
        return
    cols = ["code", "type", "status", "hardware_fp", "activated_at",
            "expires_at", "allow_vm", "note"]
    print("\t".join(cols))
    for r in rows:
        out = []
        for c in cols:
            v = r.get(c)
            if c in ("activated_at", "expires_at") and v:
                v = dt.datetime.fromtimestamp(v, dt.UTC).strftime("%Y-%m-%d %H:%M")
            if c == "hardware_fp" and isinstance(v, str):
                v = v[:8] + "…"
            out.append(str(v) if v is not None else "")
        print("\t".join(out))
    print(f"\n{len(rows)} row(s)")


def cmd_ban(args: argparse.Namespace, server: str, token: str) -> None:
    result = call(server, token, "POST", "/admin/codes/ban",
                  {"code": args.code, "reason": args.reason or ""})
    print(result)


def cmd_allow_vm(args: argparse.Namespace, server: str, token: str) -> None:
    result = call(server, token, "POST", "/admin/codes/allow_vm",
                  {"code": args.code, "allow_vm": args.on})
    print(result)


def cmd_clear_bans(args: argparse.Namespace, server: str, token: str) -> None:
    result = call(server, token, "POST", "/admin/bans/clear",
                  {"code": args.code})
    print(result)


def cmd_stats(_args: argparse.Namespace, server: str, token: str) -> None:
    result = call(server, token, "GET", "/admin/stats")
    print(json.dumps(result, indent=2, ensure_ascii=False))


def main() -> int:
    p = argparse.ArgumentParser(description="rascor license-server admin CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    gd = sub.add_parser("gen-daily",    help="generate N daily (24h) codes")
    gl = sub.add_parser("gen-lifetime", help="generate N lifetime codes")
    gu = sub.add_parser("gen-unban",    help="generate N unban codes")
    for sp, t in [(gd, "daily"), (gl, "lifetime"), (gu, "unban")]:
        sp.add_argument("count", type=int)
        sp.add_argument("--out", help="CSV output file (default: <type>_codes.csv)")
        sp.add_argument("--note", help="optional note attached to every code")
        sp.set_defaults(_type=t)

    lst = sub.add_parser("list", help="list codes (filter by --type / --status)")
    lst.add_argument("--type",   choices=["daily","lifetime","unban"])
    lst.add_argument("--status", choices=["unused","active","expired","used","revoked"])
    lst.add_argument("--limit", type=int, default=500)

    sub.add_parser("list-active", help="shortcut: list --status=active")

    ban = sub.add_parser("ban", help="revoke a code (status → revoked)")
    ban.add_argument("code")
    ban.add_argument("--reason")

    avm = sub.add_parser("allow-vm", help="allow this code to run inside a VM")
    avm.add_argument("code")
    group = avm.add_mutually_exclusive_group(required=True)
    group.add_argument("--on", action="store_true",  dest="on")
    group.add_argument("--off", action="store_false", dest="on")

    cb = sub.add_parser("clear-bans", help="clear ban entries for a given code")
    cb.add_argument("code")

    sub.add_parser("stats", help="overall stats")

    args = p.parse_args()
    server, token = load_env()

    if args.cmd in ("gen-daily", "gen-lifetime", "gen-unban"):
        args.type = args._type
        cmd_generate(args, server, token)
    elif args.cmd == "list":
        cmd_list(args, server, token)
    elif args.cmd == "list-active":
        args.type = None
        args.status = "active"
        args.limit = 5000
        cmd_list(args, server, token)
    elif args.cmd == "ban":
        cmd_ban(args, server, token)
    elif args.cmd == "allow-vm":
        cmd_allow_vm(args, server, token)
    elif args.cmd == "clear-bans":
        cmd_clear_bans(args, server, token)
    elif args.cmd == "stats":
        cmd_stats(args, server, token)
    else:
        p.print_help()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
