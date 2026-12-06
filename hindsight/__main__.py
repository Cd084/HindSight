"""python -m hindsight serve | users | run [--user NAME] [--dry-run]"""

from __future__ import annotations

import argparse
import logging
import sys

from .config import Config


def main() -> int:
    ap = argparse.ArgumentParser(prog="hindsight")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="admin page + nightly schedule")
    sub.add_parser("users", help="list users HindSight can make lists for")
    r = sub.add_parser("run", help="make lists now")
    r.add_argument("--user", help="only this user (Plex or Tautulli name)")
    r.add_argument("--dry-run", action="store_true",
                   help="print the picks instead of writing playlists (shows them to you, so test on yourself)")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    cfg = Config()
    if cfg.missing():
        print("Missing settings: " + ", ".join(cfg.missing()), file=sys.stderr)
        return 2

    if args.cmd == "serve":
        from waitress import serve
        from .web import create_app
        serve(create_app(cfg), host="0.0.0.0", port=cfg.port, threads=4)
        return 0

    from .engine import Engine
    engine = Engine(cfg)
    users = engine.users()
    if args.cmd == "users":
        for u in users:
            print(f"{u.id:>12}  {u.name}{'  (owner)' if u.owner else ''}")
        return 0

    if args.user:
        users = [u for u in users if u.name.lower() == args.user.lower()]
        if not users:
            print("No such user", file=sys.stderr)
            return 1
    for u in users:
        res = engine.run_user(u, write=not args.dry_run)
        print(f"== {u.name}: {res.status} · {res.message} · {res.seconds:.0f}s")
        if args.dry_run:
            lists = [("WATCH", res.watch)] + [(a.library.upper(), a.picks) for a in res.audio]
            for label, picks in lists:
                for i, p in enumerate(picks, 1):
                    t = f"{p.item.parent} — {p.item.title}" if p.item.parent else p.item.title
                    print(f"  {label} {i:>2}. [{p.item.kind}] {t}{'' if p.by_ai else ' *'}: {p.reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
