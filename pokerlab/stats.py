"""Stats engine and leak checks (SPEC §3 Phase 2). Pure functions over the DB; each takes a `Filter`.

Definitions (small differences from tracker software are intentional and noted here):
- VPIP/PFR/3-bet/c-bet/WTSD/W$SD come straight from the per-hand flags stored by parse_cash.
- WTSD = showdowns / hands that saw the flop; W$SD = showdowns with net > 0 / showdowns (a chopped pot
  that returns less than invested counts as a loss, as in the reference parser).
- Aggression factor = postflop (bets + raises) / postflop calls.
- Limp % counts open-limp, over-limp, SB complete and HU SB limp, over all hands.
- Cold-call % = flats of a raise (flat vs open, cold-call 3bet+) / spots where hero first acted facing a raise,
  BB excluded (BB calls are defends).
- Busts (KPI) = hands that end with hero's stack at $0 (rebuys show up as later hands, so each bust counts).
- All-in adjusted net replaces a hand's net with its all-in EV net where one was computed (heads-up, all-in
  before the river, cards shown).
- "Bet ≥ 75% pot" (leak 1) compares the chips the aggressor put in with that action to the pot before it
  (dead money and blinds included). For a raise this overstates the size slightly; fine for a flag.
"""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from .config import Config

FORMATS = {"9max": 9, "6max": 6, "HU": 2}
POSITION_ORDER = ["UTG", "UTG1", "MP", "LJ", "HJ", "CO", "BTN", "SB", "BB", "SB/BTN"]
LIMP_CATS = ("open-limp", "over-limp", "SB complete", "HU SB limp")
LIMP_LEAK_CATS = ("open-limp", "over-limp", "SB complete")   # an SB complete is an open-limp from the SB
FACING_RAISE_CATS = ("flat vs open", "fold vs open", "3-bet", "cold-call 3bet+", "fold vs 3bet+", "cold 4bet+")
COLD_CALL_CATS = ("flat vs open", "cold-call 3bet+")
RANKS = "23456789TJQKA"
BROADWAY = set("TJQKA")

# Rough 100bb BB defend range vs a single open; override with [leaks] bb_defend_range in config.toml.
DEFAULT_BB_DEFEND = ("22+, A2s+, K2s+, Q5s+, J6s+, T6s+, 96s+, 85s+, 75s+, 64s+, 54s, "
                     "A2o+, K7o+, Q8o+, J8o+, T8o+, 98o, 87o")
RIVER_CALL_FRAC = 0.75
TILT_LOSS_BB = 30
TILT_WINDOW = 20


@dataclass
class Filter:
    date_from: str | None = None     # 'YYYY-MM-DD' (UTC), inclusive
    date_to: str | None = None       # 'YYYY-MM-DD' (UTC), inclusive
    game_type: str | None = None     # 'cash' | 'mtt'
    fmt: str | None = None           # '9max' | '6max' | 'HU'
    stake: float | None = None       # big blind in $, e.g. 0.10
    position: str | None = None      # hero_pos, e.g. 'BTN'
    session_id: int | None = None    # one session (dashboard session detail)
    session_ids: tuple[int, ...] | None = None   # several sessions (review packet for one date)


def _where(f: Filter | None) -> tuple[str, list]:
    f = f or Filter()
    cl, args = [], []
    if f.date_from:
        cl.append("h.ts >= ?"); args.append(f.date_from)
    if f.date_to:
        nxt = (date.fromisoformat(f.date_to[:10]) + timedelta(days=1)).isoformat()
        cl.append("h.ts < ?"); args.append(nxt)
    if f.game_type:
        cl.append("s.game_type = ?"); args.append(f.game_type)
    if f.fmt:
        cl.append("h.max_seats = ?"); args.append(FORMATS[f.fmt])
    if f.stake is not None:
        cl.append("ABS(h.bb - ?) < 0.0001"); args.append(f.stake)
    if f.position:
        cl.append("h.hero_pos = ?"); args.append(f.position)
    if f.session_id is not None:
        cl.append("h.session_id = ?"); args.append(f.session_id)
    if f.session_ids is not None:
        cl.append(f"h.session_id IN ({','.join('?' * len(f.session_ids)) or 'NULL'})"); args.extend(f.session_ids)
    return (" WHERE " + " AND ".join(cl)) if cl else "", args


def hands(con: sqlite3.Connection, f: Filter | None = None) -> list[sqlite3.Row]:
    """Filtered hands in time order (raw_text left out)."""
    w, a = _where(f)
    return con.execute(
        "SELECT h.id, h.session_id, h.ts, h.max_seats, h.n_dealt, h.sb, h.bb, h.hero_pos, h.hero_cards,"
        " h.start_stack, h.invested, h.won, h.net, h.net_bb, h.pf_category, h.vpip, h.pfr, h.three_bet_opp,"
        " h.three_bet, h.faced_3bet_after_open, h.f3b_action, h.saw_flop, h.wtsd, h.won_sd, h.cbet_opp, h.cbet,"
        " h.pf_aggr_actions, h.pf_calls, h.river_decision, h.allin_street, h.allin_equity, h.allin_ev_net,"
        " h.allin_villain, h.allin_pot, s.game_type"
        f" FROM hands h JOIN sessions s ON s.id = h.session_id{w} ORDER BY h.ts, h.id", a).fetchall()


def pct(num: float, den: float) -> float | None:
    return round(100.0 * num / den, 1) if den else None


def _sum(rows, key) -> float:
    return sum(r[key] or 0 for r in rows)


# ---------------------------------------------------------------- KPIs and stat tables

def kpis(con: sqlite3.Connection, f: Filter | None = None) -> dict:
    rows = hands(con, f)
    n = len(rows)
    net = round(_sum(rows, "net"), 2)
    net_bb = round(_sum(rows, "net_bb"), 2)
    adj = sum(r["allin_ev_net"] if r["allin_ev_net"] is not None else r["net"] for r in rows)
    adj_bb = sum((r["allin_ev_net"] if r["allin_ev_net"] is not None else r["net"]) / r["bb"] for r in rows)
    return dict(
        hands=n, net=net, net_bb=net_bb, bb100=round(100 * net_bb / n, 2) if n else None,
        allin_adj_net=round(adj, 2), allin_adj_bb100=round(100 * adj_bb / n, 2) if n else None,
        sessions=len({r["session_id"] for r in rows}),
        busts=sum(1 for r in rows if r["start_stack"] + r["net"] < 0.01))


def preflop(con: sqlite3.Connection, f: Filter | None = None) -> dict:
    rows = hands(con, f)
    n = len(rows)
    cc_opp = [r for r in rows if r["pf_category"] in FACING_RAISE_CATS and r["hero_pos"] != "BB"]
    f3b = [r for r in rows if r["faced_3bet_after_open"]]
    return dict(
        hands=n,
        vpip=pct(_sum(rows, "vpip"), n), pfr=pct(_sum(rows, "pfr"), n),
        three_bet=pct(_sum(rows, "three_bet"), _sum(rows, "three_bet_opp")),
        three_bet_n=int(_sum(rows, "three_bet")), three_bet_opp=int(_sum(rows, "three_bet_opp")),
        limp=pct(sum(r["pf_category"] in LIMP_CATS for r in rows), n),
        cold_call=pct(sum(r["pf_category"] in COLD_CALL_CATS for r in cc_opp), len(cc_opp)),
        fold_to_3bet=pct(sum(r["f3b_action"] == "folds" for r in f3b), len(f3b)),
        fold_to_3bet_opp=len(f3b))


def postflop(con: sqlite3.Connection, f: Filter | None = None) -> dict:
    rows = hands(con, f)
    cbet, cbet_opp = int(_sum(rows, "cbet")), int(_sum(rows, "cbet_opp"))
    saw, sd, won = int(_sum(rows, "saw_flop")), int(_sum(rows, "wtsd")), int(_sum(rows, "won_sd"))
    aggr, calls = _sum(rows, "pf_aggr_actions"), _sum(rows, "pf_calls")
    return dict(
        cbet=pct(cbet, cbet_opp), cbet_n=cbet, cbet_opp=cbet_opp,
        saw_flop=saw, wtsd=pct(sd, saw), showdowns=sd, wsd=pct(won, sd), won_sd=won,
        af=round(aggr / calls, 2) if calls else None)


def by_position(con: sqlite3.Connection, f: Filter | None = None) -> list[dict]:
    groups: dict[str, list] = defaultdict(list)
    for r in hands(con, f):
        groups[r["hero_pos"] or "?"].append(r)
    order = {p: i for i, p in enumerate(POSITION_ORDER)}
    return [dict(position=p, hands=len(g), net=round(_sum(g, "net"), 2), net_bb=round(_sum(g, "net_bb"), 2),
                 vpip=pct(_sum(g, "vpip"), len(g)), pfr=pct(_sum(g, "pfr"), len(g)))
            for p, g in sorted(groups.items(), key=lambda kv: order.get(kv[0], 99))]


def by_category(con: sqlite3.Connection, f: Filter | None = None) -> list[dict]:
    groups: dict[str, list] = defaultdict(list)
    for r in hands(con, f):
        groups[r["pf_category"]].append(r)
    out = [dict(category=c, count=len(g), net=round(_sum(g, "net"), 2), net_bb=round(_sum(g, "net_bb"), 2))
           for c, g in groups.items()]
    return sorted(out, key=lambda d: -d["count"])


def river_decisions(con: sqlite3.Connection, f: Filter | None = None) -> list[dict]:
    groups: dict[str, list] = defaultdict(list)
    for r in hands(con, f):
        if r["river_decision"] and r["river_decision"] != "none":
            groups[r["river_decision"]].append(r)
    return [dict(decision=d, count=len(g), win=pct(sum(r["net"] > 0 for r in g), len(g)),
                 net=round(_sum(g, "net"), 2), hand_ids=[r["id"] for r in g])
            for d, g in sorted(groups.items(), key=lambda kv: -len(kv[1]))]


def allin_log(con: sqlite3.Connection, f: Filter | None = None) -> list[dict]:
    return [dict(hand_id=r["id"], ts=r["ts"], hero=r["hero_cards"], villain=r["allin_villain"],
                 street=r["allin_street"], equity=r["allin_equity"], pot=r["allin_pot"], net=r["net"],
                 ev_net=r["allin_ev_net"], luck=round(r["net"] - r["allin_ev_net"], 2))
            for r in hands(con, f) if r["allin_street"]]


def target_status(value: float | None, rng: list[float]) -> str | None:
    """green inside the target range, amber within 3 points of it, red beyond."""
    if value is None:
        return None
    lo, hi = rng
    if lo <= value <= hi:
        return "green"
    return "amber" if min(abs(value - lo), abs(value - hi)) <= 3 else "red"


# ---------------------------------------------------------------- hand-range notation

def combo_key(cards: str) -> str | None:
    """'Kh 2s' -> 'K2o'; 'Ah Kh' -> 'AKs'; '7c 7d' -> '77'."""
    cs = cards.split()
    if len(cs) != 2:
        return None
    (r1, s1), (r2, s2) = cs
    if RANKS.index(r1) < RANKS.index(r2):
        r1, r2 = r2, r1
    if r1 == r2:
        return r1 + r2
    return r1 + r2 + ("s" if s1 == s2 else "o")


def parse_range(text: str) -> set[str]:
    """Expand compact range notation: '22+', 'TT', 'A2s+', 'K8o+', 'AK' (both), 'A2s-A5s'."""
    out: set[str] = set()
    for tok in (t.strip() for t in text.split(",")):
        if not tok:
            continue
        if "-" in tok:
            a, b = tok.split("-")
            if a[0] == a[1]:                                   # pair span, e.g. 22-44
                lo_i, hi_i = sorted((RANKS.index(a[0]), RANKS.index(b[0])))
                out |= {RANKS[i] * 2 for i in range(lo_i, hi_i + 1)}
                continue
            hi, kinds = a[0], a[2:] or "so"
            k_lo, k_hi = sorted((RANKS.index(a[1]), RANKS.index(b[1])))
            for k in range(k_lo, k_hi + 1):
                out |= {hi + RANKS[k] + s for s in kinds} if hi != RANKS[k] else {hi * 2}
            continue
        plus = tok.endswith("+")
        tok = tok.rstrip("+")
        r1, r2, kinds = tok[0], tok[1], tok[2:] or "so"
        if r1 == r2:
            start = RANKS.index(r1)
            for i in range(start, len(RANKS) if plus else start + 1):
                out.add(RANKS[i] * 2)
            continue
        hi = RANKS.index(r1)
        lo = RANKS.index(r2)
        for k in range(lo, hi if plus else lo + 1):
            out |= {r1 + RANKS[k] + s for s in kinds}
    return out


def offsuit_non_broadway(cards: str) -> bool:
    key = combo_key(cards)
    return bool(key) and key.endswith("o") and not (key[0] in BROADWAY and key[1] in BROADWAY)


# ---------------------------------------------------------------- action replay

def replay(actions: list[sqlite3.Row]) -> list[dict]:
    """Annotate each action with the pot before it, the chips it put in, and preflop raises before it."""
    pot_prev = 0.0
    cur: dict[str, float] = defaultdict(float)
    street = "pre"
    raises = 0
    out = []
    for a in actions:
        if a["street"] != street:
            pot_prev += sum(cur.values()); cur.clear(); street = a["street"]
        pot = pot_prev + sum(cur.values())
        act, who = a["action"], a["player"]
        put = 0.0
        if act in ("posts the small blind", "posts the big blind", "posts", "calls", "bets"):
            put = a["amount"] or 0
            cur[who] += put
        elif act == "posts dead":
            put = a["amount"] or 0
            pot_prev += put
        elif act == "raises":
            put = (a["to_amount"] or 0) - cur[who]
            cur[who] = a["to_amount"] or 0
        out.append(dict(street=street, player=who, action=act, pot_before=round(pot, 2), put=round(put, 2),
                        pf_raises_before=raises if street == "pre" else None))
        if street == "pre" and act == "raises":
            raises += 1
    return out


def _actions_by_hand(con: sqlite3.Connection, ids: list[str]) -> dict[str, list]:
    out: dict[str, list] = defaultdict(list)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        for a in con.execute(f"SELECT * FROM actions WHERE hand_id IN ({','.join('?' * len(chunk))}) "
                             "ORDER BY hand_id, seq", chunk):
            out[a["hand_id"]].append(a)
    return out


def river_call_fracs(rep: list[dict], hero: str) -> list[float]:
    """For each hero river call: size of the bet/raise faced as a fraction of the pot before it."""
    fracs, last = [], None
    for a in rep:
        if a["street"] != "river":
            continue
        if a["action"] in ("bets", "raises") and a["player"] != hero:
            last = a
        elif a["action"] == "calls" and a["player"] == hero and last and last["pot_before"] > 0:
            fracs.append(last["put"] / last["pot_before"])
    return fracs


def flop_players(rep: list[dict]) -> set[str]:
    pre = [a for a in rep if a["street"] == "pre" and a["action"] not in ("collected", "does not show")]
    folded = {a["player"] for a in pre if a["action"] == "folds"}
    return {a["player"] for a in pre} - folded


# ---------------------------------------------------------------- leaks

def _flag(n: int, key: str, title: str, rows: list, **extra) -> dict:
    return dict(n=n, key=key, title=title, count=len(rows), impact=round(sum(r["net"] for r in rows), 2),
                hand_ids=[r["id"] for r in rows], **extra)


def leaks(con: sqlite3.Connection, f: Filter | None = None, cfg: Config | None = None) -> list[dict]:
    cfg = cfg or Config()
    hero = cfg.hero
    rows = hands(con, f)
    acts = _actions_by_hand(con, [r["id"] for r in rows])
    reps = {hid: replay(a) for hid, a in acts.items()}
    defend = parse_range(cfg.leaks.get("bb_defend_range", DEFAULT_BB_DEFEND))
    call_frac = cfg.leaks.get("river_call_frac", RIVER_CALL_FRAC)

    river_big = [r for r in rows if any(x >= call_frac for x in river_call_fracs(reps.get(r["id"], []), hero))]
    bb_wide = [r for r in rows if r["pf_category"] == "BB defend" and combo_key(r["hero_cards"]) not in defend]
    limps = [r for r in rows if r["pf_category"] in LIMP_LEAK_CATS]
    cold = [r for r in rows if r["pf_category"] in COLD_CALL_CATS and r["hero_pos"] != "BB"]
    call3 = [r for r in rows if offsuit_non_broadway(r["hero_cards"]) and any(
        a["street"] == "pre" and a["player"] == hero and a["action"] == "calls" and a["pf_raises_before"] >= 2
        for a in reps.get(r["id"], []))]

    missed = []
    for r in rows:
        if not (r["cbet_opp"] and not r["cbet"]):
            continue
        rep = reps.get(r["id"], [])
        if len(flop_players(rep)) != 2:
            continue
        flop = [a for a in rep if a["street"] == "flop"]
        hi = next((i for i, a in enumerate(flop) if a["player"] == hero), None)
        if hi and flop[hi]["action"] == "checks":          # villain checked first, hero checked back
            missed.append(r)

    bluffs = [r for r in rows if r["river_decision"] == "bet_called" and r["net"] < 0]

    # 8. busts and tilt
    by_sess: dict[int, list] = defaultdict(list)
    for r in rows:
        by_sess[r["session_id"]].append(r)
    busted_ids = {s["id"] for s in con.execute("SELECT id FROM sessions WHERE busted = 1")}
    busts = [g[-1] for sid, g in by_sess.items()
             if sid in busted_ids and g[-1]["start_stack"] + g[-1]["net"] < 0.01]
    # impact of a bust is the whole session's result, not just the last hand
    bust_flag = _flag(8, "busted_sessions", "Sessions that ended in a bust", busts)
    bust_flag["impact"] = round(sum(_sum(by_sess[b["session_id"]], "net") for b in busts), 2)

    triggers, window_ids, details = [], set(), []
    for g in by_sess.values():
        avg = pct(_sum(g, "vpip"), len(g))
        for i, r in enumerate(g):
            if r["net_bb"] > -TILT_LOSS_BB:
                continue
            nxt = g[i + 1:i + 1 + TILT_WINDOW]
            after = pct(_sum(nxt, "vpip"), len(nxt))
            up = after is not None and after > avg
            details.append(dict(hand_id=r["id"], vpip_after=after, vpip_session=avg, window=len(nxt), flagged=up))
            if up:
                triggers.append(r)
                window_ids |= {x["id"] for x in nxt}
    tilt_flag = _flag(8, "tilt", f"VPIP up in the {TILT_WINDOW} hands after a loss ≥ {TILT_LOSS_BB}bb", triggers,
                      details=details)
    tilt_flag["impact"] = round(sum(r["net"] for r in rows if r["id"] in window_ids), 2)

    return [
        _flag(1, "river_call_big", f"River calls facing bets ≥ {call_frac:.0%} pot", river_big),
        _flag(2, "bb_defend_wide", "BB defends outside the defend range", bb_wide),
        _flag(3, "limps", "Open-limps and over-limps", limps),
        _flag(4, "cold_call", "Cold-calls of raises outside the BB", cold),
        _flag(5, "call_3bet_offsuit", "Calling a 3-bet/squeeze with offsuit non-broadway", call3),
        _flag(6, "missed_cbet", "Missed c-bets: PFR checks back the flop heads-up", missed),
        _flag(7, "river_bluff_called", "River bets called and lost", bluffs),
        bust_flag, tilt_flag]


def leak_membership(con: sqlite3.Connection, cfg: Config | None = None) -> dict[str, list[str]]:
    """Hand id -> keys of the unfiltered leak flags it belongs to (dashboard drill-downs and 'flagged')."""
    out: dict[str, list[str]] = defaultdict(list)
    for flag in leaks(con, None, cfg):
        for hid in flag["hand_ids"]:
            if flag["key"] not in out[hid]:
                out[hid].append(flag["key"])
    return dict(out)


def summary(con: sqlite3.Connection, f: Filter | None = None, cfg: Config | None = None) -> dict:
    """Everything the dashboard needs for one filter."""
    cfg = cfg or Config()
    pre, post = preflop(con, f), postflop(con, f)
    seats = "6max" if (f and f.fmt == "6max") else "9max"
    t = cfg.targets
    targets = {
        "vpip": target_status(pre["vpip"], t[f"vpip_{seats}"]), "pfr": target_status(pre["pfr"], t[f"pfr_{seats}"]),
        "threebet": target_status(pre["three_bet"], t["threebet"]), "cbet": target_status(post["cbet"], t["cbet"]),
        "wsd": target_status(post["wsd"], t["wsd"])}
    return dict(kpis=kpis(con, f), preflop=pre, postflop=post, by_position=by_position(con, f),
                by_category=by_category(con, f), river=river_decisions(con, f), allin=allin_log(con, f),
                leaks=leaks(con, f, cfg), targets=targets)
