"""Phase 3: render templates/dashboard.html into one self-contained, offline file (SPEC §3, §5).

Python stays the single source of truth for stats: `stats.summary()` is precomputed for every
game × format × stake × date-preset combination, deduplicated by hand set. The page only switches
between those views. A compact per-hand array, filtered with the same rules as `stats._where`, feeds
the curves, session list, all-in list, leak drill-downs and the hand browser.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import webbrowser
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import stats
from .config import Config

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "templates" / "dashboard.html"
VENDOR = ROOT / "templates" / "vendor"
SIZE_BUDGET = 2_000_000                      # bytes; past this only flagged hands keep their text
GAMES = ["cash", "mtt"]
SEATS_FMT = {v: k for k, v in stats.FORMATS.items()}
DATE_PRESETS = [("all", "All time", None), ("7d", "7 days", 7), ("30d", "30 days", 30), ("90d", "90 days", 90)]
HAND_COLS = ["id", "sid", "ts", "seats", "bb", "pos", "cards", "net", "net_bb", "cat", "game", "ev", "eq",
             "ast", "vil", "pot", "rd", "flags"]
SESSION_STAT_KEYS = [("kpis", "bb100"), ("kpis", "allin_adj_net"), ("preflop", "vpip"), ("preflop", "pfr"),
                     ("preflop", "three_bet"), ("postflop", "cbet"), ("postflop", "wtsd"), ("postflop", "wsd"),
                     ("postflop", "af")]


def view_key(game: str | None, fmt: str | None, stake: float | None, preset: str) -> str:
    return "|".join([game or "all", fmt or "all", f"{stake:g}" if stake is not None else "all", preset])


def _strip(summary: dict) -> dict:
    """Drop the long id lists; the page rebuilds them from the per-hand array."""
    s = dict(summary)
    s.pop("allin", None)
    s["river"] = [{k: v for k, v in r.items() if k != "hand_ids"} for r in s["river"]]
    s["leaks"] = [{k: v for k, v in l.items() if k not in ("hand_ids", "details")} for l in s["leaks"]]
    return s


def _date_from(last_day: date, days: int | None) -> str | None:
    return None if days is None else (last_day - timedelta(days=days - 1)).isoformat()


def build_views(con: sqlite3.Connection, cfg: Config, last_day: date | None,
                fmts: list[str], stakes: list[float]) -> tuple[dict, list]:
    views: dict[str, int | None] = {}
    unique: list[dict] = []
    seen: dict[tuple, int] = {}
    for game in [None, *GAMES]:
        for fmt in [None, *fmts]:
            for stake in [None, *stakes]:
                for preset, _, days in DATE_PRESETS:
                    f = stats.Filter(date_from=_date_from(last_day, days) if last_day else None,
                                     game_type=game, fmt=fmt, stake=stake)
                    ids = [r["id"] for r in stats.hands(con, f)]
                    key = view_key(game, fmt, stake, preset)
                    if not ids:
                        views[key] = None
                        continue
                    seats = "6max" if fmt == "6max" else "9max"          # targets depend on this (summary())
                    sig = (hashlib.sha1("\n".join(ids).encode()).hexdigest(), seats)
                    if sig not in seen:
                        seen[sig] = len(unique)
                        unique.append(_strip(stats.summary(con, f, cfg)))
                    views[key] = seen[sig]
    return views, unique


def build_data(con: sqlite3.Connection, cfg: Config, size_budget: int = SIZE_BUDGET) -> dict:
    rows = stats.hands(con)
    flags = stats.leak_membership(con, cfg) if rows else {}
    last_day = date.fromisoformat(rows[-1]["ts"][:10]) if rows else None
    fmts = [SEATS_FMT[s] for s in sorted({r["max_seats"] for r in rows}, reverse=True) if s in SEATS_FMT]
    stakes = sorted({round(r["bb"], 4) for r in rows})
    views, summaries = build_views(con, cfg, last_day, fmts, stakes)

    hands = [[r["id"], r["session_id"], r["ts"], r["max_seats"], r["bb"], r["hero_pos"], r["hero_cards"],
              r["net"], r["net_bb"], r["pf_category"], r["game_type"], r["allin_ev_net"], r["allin_equity"],
              r["allin_street"], r["allin_villain"], r["allin_pot"], r["river_decision"], flags.get(r["id"], [])]
             for r in rows]

    sessions = []
    for s in con.execute("SELECT * FROM sessions ORDER BY started_at, id"):
        sm = {"kpis": stats.kpis(con, stats.Filter(session_id=s["id"])),
              "preflop": stats.preflop(con, stats.Filter(session_id=s["id"])),
              "postflop": stats.postflop(con, stats.Filter(session_id=s["id"]))}
        sessions.append(dict(id=s["id"], table=s["table_name"], seats=s["max_seats"], bb=s["bb"],
                             game=s["game_type"], start=s["started_at"], end=s["ended_at"], hands=s["hands"],
                             net=s["net"], buyins=s["buyins"], rebuys=s["rebuys"], busted=bool(s["busted"]),
                             stats={k: sm[g][k] for g, k in SESSION_STAT_KEYS}))

    texts = {r["id"]: r["raw_text"] for r in con.execute("SELECT id, raw_text FROM hands")}
    base = len(json.dumps([hands, sessions, summaries, views])) + 120_000      # + template and vendor JS
    texts_all = sum(len(t or "") + 20 for t in texts.values())
    text_mode = "all"
    if base + texts_all > size_budget:
        texts = {h: t for h, t in texts.items() if h in flags}
        text_mode = "flagged"

    return dict(
        version=1, hero=cfg.hero, currency=cfg.currency,
        generated=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        last_day=last_day.isoformat() if last_day else None,
        dims=dict(games=GAMES, fmts=fmts,
                  stakes=[dict(key=f"{bb:g}", bb=bb, label=f"{round(bb * 100, 2):g}NL") for bb in stakes],
                  dates=[dict(key=k, label=lbl, days=d, date_from=_date_from(last_day, d) if last_day else None)
                         for k, lbl, d in DATE_PRESETS]),
        targets=cfg.targets, views=views, summaries=summaries,
        hand_cols=HAND_COLS, hands=hands, sessions=sessions, texts=texts, text_mode=text_mode)


def render(data: dict, template: Path = TEMPLATE) -> str:
    html = template.read_text(encoding="utf-8")
    css = (VENDOR / "uPlot.min.css").read_text(encoding="utf-8")
    js = (VENDOR / "uPlot.iife.min.js").read_text(encoding="utf-8")
    blob = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    blob = blob.replace("<", "\\u003c")                   # keeps </script> and <!-- out of the JSON block
    out = []
    for part in html.split("/*@@"):
        if not out:
            out.append(part)
            continue
        name, rest = part.split("@@*/", 1)
        out.append({"UPLOT_CSS": css, "UPLOT_JS": js, "DATA": blob}[name] + rest)
    return "".join(out)


def build(con: sqlite3.Connection, cfg: Config, open_browser: bool = True) -> Path:
    cfg.out_dir.mkdir(parents=True, exist_ok=True)
    path = cfg.out_dir / "dashboard.html"
    path.write_text(render(build_data(con, cfg)), encoding="utf-8")
    if open_browser:
        webbrowser.open(path.resolve().as_uri())
    return path
