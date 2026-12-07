"""Review packet (`pokerlab review`, SPEC §3 Phase 4 and §7): a small Markdown file S pastes into Claude.

Picks up to --max hands from one session (or one day of sessions), writes each in the compact
one-line-per-street notation, and keeps the whole packet under ~3,000 words.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import date
from pathlib import Path

from . import stats
from .config import Config
from .parse_cash import RE_BOARD, RE_SEAT, RE_TABLE, money, position

CLOSING = "For each hand: what was the mistake (if any), the better line, and the one rule to remember."
MAX_WORDS = 2900          # SPEC says "under about 3,000"; keep a margin
MINUS = "−"
STREET_LABEL = {"pre": "PRE", "flop": "FLOP", "turn": "TURN", "river": "RIV"}
RE_LOCAL_DATE = re.compile(r"HH(\d{4})(\d{2})(\d{2})")
RE_SHOWS = re.compile(r"^(.+?) shows \[(.+?)\](?: \((.*?)(?:,| \[|\)))?")
RE_TOTAL_POT = re.compile(r"Total pot \$([\d.,]+)")
RE_MAIN_POT = re.compile(r"^Main pot \$([\d.,]+)")


class ReviewError(Exception):
    pass


# ---------------------------------------------------------------- choosing the session(s)

def local_date(session: sqlite3.Row) -> str:
    """The local date in the ACR file name (HH20261204 ...), else the UTC start date. 'YYYY-MM-DD'."""
    m = RE_LOCAL_DATE.search(session["file"])
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else session["started_at"][:10]


def _as_date(spec: str) -> str | None:
    s = spec.strip()
    if re.fullmatch(r"\d{8}", s):
        s = f"{s[:4]}-{s[4:6]}-{s[6:]}"
    try:
        return date.fromisoformat(s).isoformat()
    except ValueError:
        return None


def resolve_sessions(con: sqlite3.Connection, spec: str = "latest") -> list[sqlite3.Row]:
    """'latest' | a hand-history file (path, name or unique part of it) | a date (YYYY-MM-DD or YYYYMMDD)."""
    rows = con.execute("SELECT * FROM sessions ORDER BY started_at, id").fetchall()
    if not rows:
        raise ReviewError("No sessions in the database. Run `pokerlab import` first.")
    spec = (spec or "latest").strip()
    if spec == "latest":
        return [rows[-1]]
    d = _as_date(spec)
    if d:
        hit = [r for r in rows if local_date(r) == d] or [r for r in rows if r["started_at"][:10] == d]
        if not hit:
            raise ReviewError(f"No session on {d}.")
        return hit
    name = Path(spec).name
    hit = [r for r in rows if r["file"] == name] or [r for r in rows if name.lower() in r["file"].lower()]
    if not hit:
        raise ReviewError(f"No session matches {spec!r}.")
    if len(hit) > 1:
        raise ReviewError(f"{spec!r} matches {len(hit)} sessions: " + "; ".join(r["file"] for r in hit))
    return hit


# ---------------------------------------------------------------- choosing the hands

def total_pot(raw: str) -> float:
    m = RE_TOTAL_POT.search(raw)
    return money(m.group(1)) if m else 0.0


def select_hands(con: sqlite3.Connection, sids: list[int], hero: str, max_n: int = 10) -> list[tuple[dict, list[str]]]:
    """Up to max_n hands as (hand row, reasons), ranked: bust hand, river calls, all-ins, then the largest
    losses and the largest pots taken in turn."""
    rows = [dict(r) for r in stats.hands(con, stats.Filter(session_ids=tuple(sids)))]
    if not rows or max_n <= 0:
        return []
    ids = [r["id"] for r in rows]
    q = ",".join("?" * len(ids))
    pots = {i: total_pot(t) for i, t in con.execute(f"SELECT id, raw_text FROM hands WHERE id IN ({q})", ids)}
    hero_allin = {r[0] for r in con.execute(
        f"SELECT DISTINCT hand_id FROM actions WHERE hand_id IN ({q}) AND player = ? AND is_allin = 1", ids + [hero])}
    for r in rows:
        r["pot"] = pots.get(r["id"], 0.0)

    busts = [r for r in rows if r["start_stack"] + r["net"] < 0.01]
    river_calls = sorted((r for r in rows if r["river_decision"] == "called"), key=lambda r: r["net_bb"])
    allins = sorted((r for r in rows if r["allin_street"] or r["id"] in hero_allin), key=lambda r: -r["pot"] / r["bb"])
    losses = sorted((r for r in rows if r["net"] < 0), key=lambda r: r["net_bb"])
    big_pots = sorted((r for r in rows if r["vpip"] and r["pot"] > 0), key=lambda r: -r["pot"] / r["bb"])

    picked: dict[str, tuple[dict, list[str]]] = {}

    def take(r: dict, why: str) -> bool:
        if r["id"] in picked:
            if why not in picked[r["id"]][1]:
                picked[r["id"]][1].append(why)
            return False
        if len(picked) >= max_n:
            return False
        picked[r["id"]] = (r, [why])
        return True

    for r in busts:
        take(r, "bust")
    for r in river_calls:
        take(r, "river call")
    for r in allins:
        take(r, "all-in")
    li = pi = 0
    while len(picked) < max_n and (li < len(losses) or pi < len(big_pots)):
        while li < len(losses) and not take(losses[li], "big loss") and len(picked) < max_n:
            li += 1
        li += 1
        while pi < len(big_pots) and not take(big_pots[pi], "big pot") and len(picked) < max_n:
            pi += 1
        pi += 1
    # tag the reasons a picked hand also qualifies for
    for r in losses[:max_n]:
        if r["id"] in picked and "big loss" not in picked[r["id"]][1]:
            picked[r["id"]][1].append("big loss")
    return list(picked.values())


# ---------------------------------------------------------------- notation (SPEC §7)

def m(x: float) -> str:
    """Bet size: 0.16 -> '.16', 1.14 -> '1.14'."""
    s = f"{x:.2f}"
    return s[1:] if s.startswith("0.") else s


def signed_money(x: float) -> str:
    return f"{MINUS if x < 0 else '+'}${abs(x):.2f}"


def signed(x: float, nd: int = 1) -> str:
    return f"{MINUS if x < 0 else '+'}{abs(x):.{nd}f}"


def xbb(x: float) -> str:
    return f"{x:.1f}".rstrip("0").rstrip(".")


def stake_label(max_seats: int, bb: float) -> str:
    fmt = "HU" if max_seats == 2 else f"{max_seats}-max"
    return f"{fmt} {round(bb * 100):g}NL"


def parse_raw(raw: str) -> dict:
    """Button, seat stacks, board cards per street, the 'Main pot' after each street header, shown cards."""
    lines = raw.strip().split("\n")
    mt = RE_TABLE.match(lines[1])
    btn = int(mt.group(3)) if mt else 0
    seats: dict[str, tuple[int, float]] = {}
    for ln in lines[2:]:
        if ln.startswith("*** HOLE"):
            break
        ms = RE_SEAT.match(ln)
        if ms:
            seats[ms.group(2)] = (int(ms.group(1)), money(ms.group(3)))
    boards: dict[str, list[str]] = {}
    pots: dict[str, float] = {}
    shown: list[tuple[str, str, str]] = []
    street = "pre"
    for ln in lines:
        for key, st in (("*** FLOP", "flop"), ("*** TURN", "turn"), ("*** RIVER", "river")):
            if ln.startswith(key):
                street = st
                cards = RE_BOARD.findall(ln)[-1].split()
                boards[st] = cards
        if ln.startswith("*** SUMMARY"):
            break
        mp = RE_MAIN_POT.match(ln)
        if mp and street in boards and street not in pots:
            pots[street] = money(mp.group(1))
        ms = RE_SHOWS.match(ln)
        if ms:
            desc = (ms.group(3) or "").strip()
            desc = re.sub(r"^(a|an) ", "", desc)
            shown.append((ms.group(1), ms.group(2).replace(" ", ""), desc))
    return dict(btn=btn, seats=seats, boards=boards, pots=pots, shown=shown)


def notate(hand: dict, raw: str, actions: list, hero: str, reasons: list[str] | None = None) -> list[str]:
    """One hand in the compact notation: a header line, then one line per street the hero took part in."""
    info = parse_raw(raw)
    seats, bb = info["seats"], hand["bb"]
    pre = [a for a in actions if a["street"] == "pre"]
    active: list[str] = []
    for a in pre:
        if a["player"] not in active and a["player"] in seats:
            active.append(a["player"])
    sbp = next((a["player"] for a in pre if a["action"] == "posts the small blind"), None)
    bbp = next((a["player"] for a in pre if a["action"] == "posts the big blind"), None)
    pos = {p: position(p, active, seats, info["btn"], sbp, bbp) or "?" for p in active}

    contested = [p for p in active if p != hero and any(
        a["player"] == p and a["action"] in ("calls", "raises", "bets", "checks") for a in actions)]
    flop_villains = [p for p in contested if any(
        a["player"] == p and a["street"] != "pre" and a["action"] not in ("collected", "does not show")
        for a in actions)]
    folded_pre = {a["player"] for a in pre if a["action"] == "folds"}
    if "flop" in info["boards"]:
        flop_villains = [p for p in contested if p not in folded_pre]
    heads_up = len(flop_villains) == 1

    def label(p: str, street: str) -> str:
        if p == hero:
            return "H"
        if street != "pre" and heads_up and p == flop_villains[0]:
            return "V"
        return pos.get(p, p)

    hero_stack = seats.get(hero, (0, hand["start_stack"]))[1]
    eff = min(hero_stack, max(seats[p][1] for p in contested)) if contested else hero_stack
    head = [f"#{hand['id']}", stake_label(hand["max_seats"], bb), hand["hero_pos"] or "?",
            (hand["hero_cards"] or "").replace(" ", ""), f"{eff / bb:.0f}bb eff"]
    if contested:
        head.append("vs " + ", ".join(pos[p] for p in contested))
    head.append(f"net {signed_money(hand['net'])}")
    if reasons:
        head.append("why: " + ", ".join(reasons))
    out = [" · ".join(head)]

    hero_folded = False
    for st in ("pre", "flop", "turn", "river"):
        if hero_folded or (st != "pre" and st not in info["boards"]):
            break
        toks: list[str] = []
        folds = []

        def flush():
            if folds:
                toks.append("folds" if len(folds) > 1 else f"{label(folds[0], st)} f" if st != "pre"
                            else f"{label(folds[0], st)} fold")
                folds.clear()

        for a in (x for x in actions if x["street"] == st):
            act, who = a["action"], a["player"]
            if act.startswith("posts") or act in ("collected", "does not show"):
                continue
            if act == "folds" and who != hero:
                folds.append(who)
                continue
            flush()
            lab, allin = label(who, st), bool(a["is_allin"])
            if st == "pre":
                if act == "raises":
                    tok = f"jam {xbb(a['to_amount'] / bb)}bb" if allin else f"{xbb(a['to_amount'] / bb)}x"
                else:
                    tok = {"calls": "call", "checks": "check", "folds": "fold", "bets": "bet"}[act]
                    if allin:
                        tok += " all-in"
            else:
                if act in ("bets", "raises"):
                    amt = a["to_amount"] if act == "raises" else a["amount"]
                    tok = f"jam {m(amt)}" if allin else f"{act[0]}{m(amt)}"
                else:
                    tok = {"calls": "c", "checks": "x", "folds": "f"}[act]
                    if allin and act == "calls":
                        tok += " all-in"
            toks.append(f"{lab} {tok}")
            if who == hero and act == "folds":
                hero_folded = True
                break
        flush()
        if st == "pre":
            out.append("PRE  " + ", ".join(toks))
        else:
            cards = info["boards"][st] if st == "flop" else info["boards"][st][-1:]
            pot = info["pots"].get(st)
            lead = f"{STREET_LABEL[st]:<5}{' '.join(cards)}" + (f" ({pot:.2f})" if pot is not None else "")
            out.append((f"{lead:<22}" + ", ".join(toks)).rstrip())
    if not hero_folded:
        sd = [f"{label(w, 'river')} {c}" + (f" {d}" if d else "") for w, c, d in info["shown"] if w != hero]
        if sd:
            out[-1] = out[-1].rstrip() + "  → " + "; ".join(sd)
    return out


# ---------------------------------------------------------------- the packet

def _pct(x) -> str:
    return "–" if x is None else f"{x:g}%"


def header(con: sqlite3.Connection, sessions: list[sqlite3.Row], cfg: Config) -> tuple[list[str], dict]:
    f = stats.Filter(session_ids=tuple(s["id"] for s in sessions))
    k, pre, post = stats.kpis(con, f), stats.preflop(con, f), stats.postflop(con, f)
    flags = stats.leaks(con, f, cfg)
    days = sorted({local_date(s) for s in sessions})
    tables = ", ".join(dict.fromkeys(s["table_name"] for s in sessions))
    games = ", ".join(dict.fromkeys(stake_label(s["max_seats"], s["bb"]) for s in sessions))
    bb100 = "–" if k["bb100"] is None else signed(k["bb100"])
    lines = [
        f"# PokerLab review · {' to '.join(dict.fromkeys([days[0], days[-1]]))} · {tables}",
        "",
        f"{games} · {len(sessions)} session(s) · {k['hands']} hands · net {signed_money(k['net'])}"
        f" ({signed(k['net_bb'])}bb, {bb100} bb/100) · all-in adj {signed_money(k['allin_adj_net'])} · busts {k['busts']}",
        f"VPIP {_pct(pre['vpip'])} · PFR {_pct(pre['pfr'])} · 3-bet {_pct(pre['three_bet'])}"
        f" · c-bet {post['cbet_n']}/{post['cbet_opp']} · WTSD {_pct(post['wtsd'])} · W$SD {_pct(post['wsd'])}",
        "",
        "Biggest leak flags:",
    ]
    top = sorted((fl for fl in flags if fl["count"]), key=lambda fl: fl["impact"])[:3]
    lines += [f"- {fl['title']}: {fl['count']} hand(s), {signed_money(fl['impact'])}" for fl in top] or ["- none"]
    membership: dict[str, list[str]] = {}
    for fl in flags:
        if fl["key"] == "busted_sessions":
            continue
        for hid in fl["hand_ids"]:
            membership.setdefault(hid, []).append(fl["key"].replace("_", " "))
    return lines, membership


LEGEND = ("Notation: H = hero, V = the one villain postflop (positions when multiway); preflop sizes in bb (2.5x),"
          " postflop in $ (b.41 bet, r1.20 raise to, c call, x check, f fold); (pot) = pot at the start of the street.")


def render(con: sqlite3.Connection, sessions: list[sqlite3.Row], cfg: Config, max_n: int = 10) -> str:
    head, membership = header(con, sessions, cfg)
    picked = select_hands(con, [s["id"] for s in sessions], cfg.hero, max_n)
    blocks = []
    for r, why in picked:
        raw = con.execute("SELECT raw_text FROM hands WHERE id = ?", (r["id"],)).fetchone()[0]
        acts = con.execute("SELECT * FROM actions WHERE hand_id = ? ORDER BY seq", (r["id"],)).fetchall()
        tags = why + [k for k in membership.get(r["id"], []) if k not in why]
        blocks.append("\n".join(notate(r, raw, acts, cfg.hero, tags)))

    def assemble(bs: list[str]) -> str:
        body = ["", f"## {len(bs)} hand(s) to review", "", LEGEND, "", "```", "\n\n".join(bs), "```", "", CLOSING]
        return "\n".join(head + body) + "\n"

    text = assemble(blocks)
    while blocks and len(text.split()) > MAX_WORDS:
        blocks.pop()
        text = assemble(blocks)
    return text


def write_review(con: sqlite3.Connection, cfg: Config, session: str = "latest", max_n: int = 10) -> Path:
    sessions = resolve_sessions(con, session)
    text = render(con, sessions, cfg, max_n)
    day = max(local_date(s) for s in sessions).replace("-", "")
    out = Path(cfg.out_dir).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"review_{day}.md"
    path.write_text(text, encoding="utf-8")
    return path
