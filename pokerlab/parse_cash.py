"""ACR cash-game hand-history parser. Ported from reference/acr_parser_reference.py (verified against
tests/expected.json); quirks are listed in SPEC §6. Hero comes from config instead of being hard-coded."""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .equity import equity

POSNAMES = ["BTN", "CO", "HJ", "LJ", "MP", "UTG1", "UTG"]

RE_HEADER = re.compile(r"Hand #(\d+) - Holdem \(No Limit\) - \$([\d.]+)/\$([\d.]+) - (\S+ \S+) UTC")
RE_TABLE = re.compile(r"(.+) (\d)-max Seat #(\d) is the button")
RE_SEAT = re.compile(r"Seat (\d): (.+?) \(\$([\d.,]+)\)")
RE_ACTION = re.compile(
    r"(.+?) (posts the small blind|posts the big blind|posts dead|posts|folds|checks|calls|bets|raises"
    r"|shows|collected|does not show)(.*)$")
RE_UNCALLED = re.compile(r"Uncalled bet \(\$([\d.,]+)\) returned to (.+)$")
RE_BOARD = re.compile(r"\[([^\]]+)\]")
RE_SPLIT = re.compile(r"\n\s*\n")

# Lines that are understood but carry nothing we store; anything else is reported by `doctor`.
RE_KNOWN = re.compile(
    r"^(Hand #|Seat \d|\*\*\* |Dealt to |Main pot|Total pot|Board \[|Uncalled bet|.+ (posts|folds|checks|calls|bets"
    r"|raises|shows|collected|does not show)\b|.+ (sits out|is sitting out|waits for big blind)\s*$"
    r"|.+ \d-max Seat #\d is the button)")

STREETS = ("pre", "flop", "turn", "river")
VOLUNTARY = ("folds", "checks", "calls", "bets", "raises")


def money(s: str) -> float:
    return float(s.replace("$", "").replace(",", ""))


@dataclass
class Action:
    seq: int
    street: str
    player: str
    action: str
    amount: float | None
    to_amount: float | None
    is_allin: bool


@dataclass
class Hand:
    id: str
    ts: str                 # UTC, "YYYY/MM/DD HH:MM:SS" as in the file
    file: str
    table_name: str
    max_seats: int
    n_dealt: int
    sb: float
    bb: float
    hero_pos: str | None
    hero_cards: str
    start_stack: float
    invested: float
    won: float
    net: float
    net_bb: float
    pf_category: str
    vpip: bool
    pfr: bool
    three_bet_opp: bool
    three_bet: bool
    faced_3bet_after_open: bool
    f3b_action: str | None
    saw_flop: bool
    wtsd: bool
    won_sd: bool
    cbet_opp: bool | None
    cbet: bool | None
    pf_aggr_actions: int
    pf_calls: int
    river_decision: str
    allin_street: str | None
    allin_equity: float | None
    allin_ev_net: float | None
    allin_villain: str | None
    allin_pot: float | None
    raw_text: str
    actions: list[Action] = field(default_factory=list)
    unparsed: list[str] = field(default_factory=list)


def position(player: str, active: list[str], seats: dict[str, tuple[int, float]], btn: int,
             sbp: str | None, bbp: str | None) -> str | None:
    """Table position of `player` among the players who acted preflop (approximate with dead buttons)."""
    order = sorted(active, key=lambda p: (seats[p][0] - btn - 1) % 10)
    if len(active) == 2:
        return "BB" if player == bbp else "SB/BTN"
    if player == sbp:
        return "SB"
    if player == bbp:
        return "BB"
    nonblind = [p for p in order if p not in (sbp, bbp)]
    if player not in nonblind:
        return None
    idx_from_end = len(nonblind) - 1 - nonblind.index(player)
    if idx_from_end == len(nonblind) - 1 and idx_from_end > 0:
        return "UTG"
    return POSNAMES[idx_from_end] if idx_from_end < len(POSNAMES) else "UTG"


def river_decision(acts: list[dict], hero: str) -> str:
    river = [a for a in acts if a["st"] == "river" and a["act"] in VOLUNTARY]
    idx = [i for i, a in enumerate(river) if a["who"] == hero]
    if not idx:
        return "none"
    last = river[idx[-1]]
    act = last["act"]
    if act == "folds":
        return "folded"
    if act == "calls":
        return "called"
    if act in ("bets", "raises"):
        later = river[idx[-1] + 1:]
        return "bet_called" if any(a["act"] == "calls" for a in later) else "bet_fold_win"
    if act == "checks" and not any(a["act"] in ("bets", "raises") for a in river):
        return "checked_down"
    return "none"


def parse_hand(h: str, fname: str, hero: str) -> Hand | None:
    h = h.strip()
    lines = h.split("\n")
    m = RE_HEADER.match(lines[0])
    if not m:
        return None
    hid, sb, bb, ts = m.group(1), float(m.group(2)), float(m.group(3)), m.group(4)
    m2 = RE_TABLE.match(lines[1])
    table, maxp, btn = m2.group(1), int(m2.group(2)), int(m2.group(3))
    seats: dict[str, tuple[int, float]] = {}
    for ln in lines[2:]:
        ms = RE_SEAT.match(ln)
        if ms and "***" not in ln:
            seats[ms.group(2)] = (int(ms.group(1)), money(ms.group(3)))
        if ln.startswith("*** HOLE"):
            break
    if hero not in seats:
        return None
    hero_re = re.escape(hero)
    re_dealt = re.compile(r"Dealt to " + hero_re + r" \[(.+?)\]")

    # --- split streets
    street = "pre"
    acts: list[dict] = []
    boards: dict[str, list[str]] = {}
    cards = None
    shown: dict[str, list[str]] = {}
    sbp = bbp = None
    for ln in lines:
        if ln.startswith("*** FLOP"):
            street = "flop"; boards["flop"] = RE_BOARD.findall(ln)[-1].split(); continue
        if ln.startswith("*** TURN"):
            street = "turn"; boards["turn"] = RE_BOARD.findall(ln)[-1].split(); continue
        if ln.startswith("*** RIVER"):
            street = "river"; boards["river"] = RE_BOARD.findall(ln)[-1].split(); continue
        if ln.startswith("*** SHOW"):
            street = "sd"; continue
        if ln.startswith("*** SUMMARY"):
            street = "summary"; continue
        md = re_dealt.match(ln)
        if md:
            cards = md.group(1).split()
        if street in ("pre", "flop", "turn", "river", "sd"):
            ma = RE_ACTION.match(ln)
            if ma and not ln.startswith(("Seat ", "Main pot", "Uncalled")):
                who, act, rest = ma.group(1), ma.group(2), ma.group(3)
                if who.startswith("Dealt"):
                    continue
                if act == "shows":
                    sc = re.search(r"\[(.+?)\]", rest)
                    if sc:
                        c = sc.group(1).split()
                        if "-" not in c:       # partial shows ("3s -") are ignored for equity
                            shown[who] = c
                    continue
                if act == "posts the small blind":
                    sbp = who
                if act == "posts the big blind":
                    bbp = who
                amt = to = None
                mm = re.search(r"\$([\d.,]+) to \$([\d.,]+)", rest)
                if mm:
                    amt, to = money(mm.group(1)), money(mm.group(2))
                else:
                    mm = re.search(r"\$([\d.,]+)", rest)
                    if mm:
                        amt = money(mm.group(1))
                acts.append(dict(st=street if street != "sd" else "river", who=who, act=act, amt=amt, to=to,
                                 allin="all-in" in rest))

    # --- investment per player (live posts count toward calls; dead posts don't)
    cur: dict[str, float] = defaultdict(float)
    contrib: dict[str, float] = defaultdict(float)
    laststreet = "pre"

    def flush():
        for k, v in cur.items():
            contrib[k] += v
        cur.clear()

    for a in acts:
        if a["st"] != laststreet:
            flush(); laststreet = a["st"]
        w = a["who"]
        if a["act"] in ("posts the small blind", "posts the big blind", "posts", "calls", "bets"):
            cur[w] += a["amt"] or 0
        elif a["act"] == "posts dead":
            contrib[w] += a["amt"] or 0
        elif a["act"] == "raises":
            cur[w] = a["to"]
    flush()
    for ln in lines:
        mu = RE_UNCALLED.match(ln)
        if mu:
            contrib[mu.group(2)] -= money(mu.group(1))
    won = sum(money(x) for x in re.findall(hero_re + r" collected \$([\d.,]+)", h))
    if not won:
        mw = re.search(r"Seat \d: " + hero_re + r".* won \$([\d.,]+)", h)
        if mw:
            won = money(mw.group(1))
    net = won - contrib[hero]

    # --- positions (approximate with dead buttons / sit-outs)
    active: list[str] = []
    for a in acts:
        if a["st"] == "pre" and a["who"] not in active and a["who"] in seats:
            active.append(a["who"])
    pos = position(hero, active, seats, btn, sbp, bbp)

    # --- preflop classification
    raises = limpers = 0
    hero_first = None
    hero_acts: list[tuple[str, int, int]] = []
    pfr_last = None
    for a in acts:
        if a["st"] != "pre" or a["act"].startswith("posts") or a["act"] in ("collected", "does not show"):
            continue
        if a["who"] == hero:
            hero_acts.append((a["act"], raises, limpers))
            if hero_first is None:
                hero_first = (a["act"], raises, limpers)
        if a["act"] == "raises":
            raises += 1; pfr_last = a["who"]
        elif a["act"] == "calls" and raises == 0:
            limpers += 1 if a["who"] != hero else 0
    cat = "none"
    if hero_first:
        act, r, l = hero_first
        if r == 0:
            if act == "raises":
                cat = "open-raise" if l == 0 else "iso-raise"
            elif act == "calls":
                cat = "SB complete" if pos == "SB" and l == 0 else "open-limp" if l == 0 else "over-limp"
                if pos == "SB/BTN":
                    cat = "HU SB limp"
            elif act == "checks":
                cat = "BB check"
            elif act == "folds":
                cat = "fold unopened"
        elif r == 1:
            if act == "calls":
                cat = "BB defend" if pos == "BB" else "flat vs open"
            elif act == "raises":
                cat = "3-bet"
            elif act == "folds":
                cat = "fold vs open"
        else:
            if act == "calls":
                cat = "cold-call 3bet+"
            elif act == "raises":
                cat = "cold 4bet+"
            elif act == "folds":
                cat = "fold vs 3bet+"
    vpip = any(a in ("calls", "raises") for a, _, _ in hero_acts)
    pfr = any(a == "raises" for a, _, _ in hero_acts)
    opp3 = next((a for a in hero_acts if a[1] == 1), None)       # first time hero faces exactly one raise
    three_bet_opp = opp3 is not None
    three_bet = bool(opp3 and opp3[0] == "raises")
    f3b_action = None
    if hero_first and hero_first[0] == "raises" and hero_first[1] == 0 and len(hero_acts) > 1:
        f3b_action = hero_acts[1][0]                               # action returns to opener only on a re-raise
    saw_flop = "flop" in boards and not any(
        a["who"] == hero and a["act"] == "folds" and a["st"] == "pre" for a in acts)
    hero_folded = any(a["who"] == hero and a["act"] == "folds" for a in acts)
    wtsd = ("*** SHOW DOWN" in h) and not hero_folded and saw_flop

    # --- postflop aggression
    pf = [a for a in acts if a["st"] != "pre" and a["who"] == hero]
    aggr = sum(1 for a in pf if a["act"] in ("bets", "raises"))
    calls = sum(1 for a in pf if a["act"] == "calls")

    # --- c-bet
    cbet_opp = cbet = None
    if pfr_last == hero and saw_flop:
        before = []
        for a in (a for a in acts if a["st"] == "flop"):
            if a["who"] == hero:
                if all(b["act"] == "checks" for b in before):
                    cbet_opp = True; cbet = a["act"] == "bets"
                break
            before.append(a)

    # --- all-in EV (heads-up showdowns only)
    allin_street = allin_eq = allin_ev = allin_vill = allin_pot = None
    if wtsd and cards and len([p for p in shown if p != hero]) == 1:
        vill = [shown[p] for p in shown if p != hero][0]
        last_bet_st = None
        for a in acts:
            if a["act"] in ("bets", "raises", "calls"):
                last_bet_st = a["st"]
        if any(a["allin"] for a in acts) and last_bet_st != "river":
            bd = boards.get(last_bet_st, []) if last_bet_st != "pre" else []
            allin_eq = equity(cards, vill, bd)
            allin_pot = sum(money(x) for x in re.findall(r"collected \$([\d.,]+)", h))
            allin_ev = allin_eq * allin_pot - contrib[hero]
            allin_street, allin_vill = last_bet_st, " ".join(vill)

    actions = [Action(i, a["st"], a["who"], a["act"], a["amt"], a["to"], a["allin"]) for i, a in enumerate(acts)]
    unparsed = [ln for ln in lines if ln.strip() and not RE_KNOWN.match(ln)]
    return Hand(
        id=hid, ts=ts, file=Path(fname).name, table_name=table, max_seats=maxp, n_dealt=len(active),
        sb=sb, bb=bb, hero_pos=pos, hero_cards=" ".join(cards or []), start_stack=seats[hero][1],
        invested=round(contrib[hero], 2), won=round(won, 2), net=round(net, 2), net_bb=round(net / bb, 2),
        pf_category=cat, vpip=vpip, pfr=pfr, three_bet_opp=three_bet_opp, three_bet=three_bet,
        faced_3bet_after_open=f3b_action is not None, f3b_action=f3b_action, saw_flop=saw_flop, wtsd=wtsd,
        won_sd=wtsd and net > 0, cbet_opp=cbet_opp, cbet=cbet, pf_aggr_actions=aggr, pf_calls=calls,
        river_decision=river_decision(acts, hero), allin_street=allin_street, allin_equity=allin_eq,
        allin_ev_net=None if allin_ev is None else round(allin_ev, 2), allin_villain=allin_vill,
        allin_pot=allin_pot, raw_text=h, actions=actions, unparsed=unparsed)


def read_text(path: str | Path) -> str:
    """Read a hand-history file (read-only), normalising CRLF line endings."""
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read().replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿")


def parse_file(path: str | Path, hero: str) -> tuple[list[Hand], int]:
    """Parse every hand in a file. Returns (hands sorted by timestamp, count of hand blocks skipped)."""
    hands, skipped = [], 0
    for blk in RE_SPLIT.split(read_text(path)):
        if blk.strip().startswith("Hand #"):
            r = parse_hand(blk, str(path), hero)
            if r:
                hands.append(r)
            else:
                skipped += 1
    hands.sort(key=lambda r: (r.ts, r.id))     # files are not in chronological order
    return hands, skipped
