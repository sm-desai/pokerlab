"""pokerlab command line. Every command runs the ACR guard first (SPEC §0.1)."""
from __future__ import annotations

import argparse
import sys

from . import config, db, guard


def cmd_import(cfg: config.Config) -> int:
    con = db.connect(cfg.db_path)
    res = db.import_dir(con, cfg.hh_dir, cfg.hero)
    print(f"Imported {res.files_parsed} file(s) ({res.files_skipped} unchanged), {res.hands_added} new hand(s).")
    return 0


def cmd_doctor(cfg: config.Config) -> int:
    rep = db.doctor(db.connect(cfg.db_path))
    print(db.format_doctor(rep))
    return 0 if rep.ok else 1


def cmd_build(cfg: config.Config, open_browser: bool = True) -> int:
    from . import build
    path = build.build(db.connect(cfg.db_path), cfg, open_browser=open_browser)
    print(f"Wrote {path} ({path.stat().st_size / 1e6:.2f} MB).")
    return 0


def cmd_review(cfg: config.Config, args) -> int:
    from . import review
    try:
        path = review.write_review(db.connect(cfg.db_path), cfg, args.session, args.max)
    except review.ReviewError as e:
        print(f"pokerlab review: {e}")
        return 1
    print(f"Wrote {path} ({len(path.read_text(encoding='utf-8').split())} words).")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="pokerlab", description="Post-session ACR hand-history review.")
    p.add_argument("--config", help="path to config.toml")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("import", help="parse new or changed hand-history files")
    b = sub.add_parser("build", help="write the dashboard")
    b.add_argument("--no-open", action="store_true", help="don't open it in the browser")
    r = sub.add_parser("review", help="write the review packet")
    r.add_argument("--session", default="latest")
    r.add_argument("--max", type=int, default=10)
    sub.add_parser("doctor", help="parser self-check")
    args = p.parse_args(argv)

    cfg = config.load(args.config)
    guard.check(cfg.acr_process_names)

    if args.cmd == "import":
        return cmd_import(cfg)
    if args.cmd == "doctor":
        return cmd_doctor(cfg)
    if args.cmd == "build":
        return cmd_build(cfg, open_browser=not args.no_open)
    if args.cmd == "review":
        return cmd_review(cfg, args)
    return cmd_import(cfg) or cmd_build(cfg)


if __name__ == "__main__":
    sys.exit(main())
