"""REFERENCE ONLY - prototype ACR cash-game parser written during a one-off analysis.
Verified: 542 hands across 16 files reconcile to stack continuity (see tests/expected.json).
Known limits: position labels are approximate with dead buttons / sit-outs; HERO is hardcoded;
regex-per-line design; no tournament support. Port the logic into the package, don't import this file.
Usage: python acr_parser_reference.py <hand_history_dir> [out.json]
"""
import re, sys, glob, os, json, itertools, random
from collections import defaultdict
from treys import Card, Evaluator

HERO = 'Hero'
EV = Evaluator()
POSNAMES = ['BTN', 'CO', 'HJ', 'LJ', 'MP', 'UTG1', 'UTG']


def money(s):
    return float(s.replace('$', '').replace(',', ''))


def equity(hero, vill, board, n=20000):
    deck = [r + s for r in '23456789TJQKA' for s in 'shdc']
    used = set(hero + vill + board)
    rest = [c for c in deck if c not in used]
    need = 5 - len(board)
    hc = [Card.new(c) for c in hero]; vc = [Card.new(c) for c in vill]; bc = [Card.new(c) for c in board]
    w = 0.0
    if need == 0:
        a = EV.evaluate(bc, hc); b = EV.evaluate(bc, vc)
        return 1.0 if a < b else 0.5 if a == b else 0.0
    combos = list(itertools.combinations(rest, need))
    if len(combos) > n:
        random.seed(7); combos = random.sample(combos, n)
    for c in combos:
        bb = bc + [Card.new(x) for x in c]
        a = EV.evaluate(bb, hc); b = EV.evaluate(bb, vc)
        w += 1 if a < b else 0.5 if a == b else 0
    return w / len(combos)


def parse_hand(h, fname):
    lines = h.strip().split('\n')
    m = re.match(r'Hand #(\d+) - Holdem \(No Limit\) - \$([\d.]+)/\$([\d.]+) - (\S+ \S+) UTC', lines[0])
    if not m:
        return None
    hid, sb, bb, ts = m.group(1), float(m.group(2)), float(m.group(3)), m.group(4)
    m2 = re.match(r'(.+) (\d)-max Seat #(\d) is the button', lines[1])
    table, maxp, btn = m2.group(1), int(m2.group(2)), int(m2.group(3))
    seats = {}
    for ln in lines[2:]:
        ms = re.match(r'Seat (\d): (.+?) \(\$([\d.,]+)\)', ln)
        if ms and '***' not in ln:
            seats[ms.group(2)] = (int(ms.group(1)), money(ms.group(3)))
        if ln.startswith('*** HOLE'):
            break
    if HERO not in seats:
        return None
    # split streets
    street = 'pre'; acts = []; boards = {}
    cards = None; shown = {}
    sbp = bbp = None
    for ln in lines:
        if ln.startswith('*** FLOP'):
            street = 'flop'; boards['flop'] = re.findall(r'\[([^\]]+)\]', ln)[-1].split()
            continue
        if ln.startswith('*** TURN'):
            street = 'turn'; boards['turn'] = re.findall(r'\[([^\]]+)\]', ln)[-1].split(); continue
        if ln.startswith('*** RIVER'):
            street = 'river'; boards['river'] = re.findall(r'\[([^\]]+)\]', ln)[-1].split(); continue
        if ln.startswith('*** SHOW'):
            street = 'sd'; continue
        if ln.startswith('*** SUMMARY'):
            street = 'summary'; continue
        md = re.match(r'Dealt to ' + HERO + r' \[(.+?)\]', ln)
        if md:
            cards = md.group(1).split()
        if street in ('pre', 'flop', 'turn', 'river', 'sd'):
            ma = re.match(r'(.+?) (posts the small blind|posts the big blind|posts dead|posts|folds|checks|calls|bets|raises|shows|collected|does not show)(.*)$', ln)
            if ma and not ln.startswith('Seat ') and not ln.startswith('Main pot') and not ln.startswith('Uncalled'):
                who, act, rest = ma.group(1), ma.group(2), ma.group(3)
                if who.startswith('Dealt'):
                    continue
                if act == 'shows':
                    sc = re.search(r'\[(.+?)\]', rest)
                    if sc:
                        c = sc.group(1).split()
                        if '-' not in c:
                            shown[who] = c
                    continue
                if act == 'posts the small blind': sbp = who
                if act == 'posts the big blind': bbp = who
                amt = None; to = None
                mm = re.search(r'\$([\d.,]+) to \$([\d.,]+)', rest)
                if mm:
                    amt, to = money(mm.group(1)), money(mm.group(2))
                else:
                    mm = re.search(r'\$([\d.,]+)', rest)
                    if mm: amt = money(mm.group(1))
                acts.append(dict(st=street if street != 'sd' else 'river', who=who, act=act, amt=amt, to=to,
                                 allin='all-in' in rest))
    # hero investment
    inv = 0.0; cur = defaultdict(float); laststreet = 'pre'
    contrib = defaultdict(float)
    def flush():
        for k, v in cur.items(): contrib[k] += v
        cur.clear()
    for a in acts:
        if a['st'] != laststreet:
            flush(); laststreet = a['st']
        w = a['who']
        if a['act'] in ('posts the small blind', 'posts the big blind', 'posts', 'calls', 'bets'):
            cur[w] += a['amt'] or 0
        elif a['act'] == 'posts dead':
            contrib[w] += a['amt'] or 0
        elif a['act'] == 'raises':
            cur[w] = a['to']
        elif a['act'] == 'collected':
            pass
    flush()
    for ln in lines:
        mu = re.match(r'Uncalled bet \(\$([\d.,]+)\) returned to (.+)$', ln)
        if mu: contrib[mu.group(2)] -= money(mu.group(1))
    won = sum(money(x) for x in re.findall(HERO + r' collected \$([\d.,]+)', h))
    if not won:
        mw = re.search(r'Seat \d: ' + HERO + r'.* won \$([\d.,]+)', h)
        if mw: won = money(mw.group(1))
    net = won - contrib[HERO]

    # positions
    active = []
    for a in acts:
        if a['st'] == 'pre' and a['who'] not in active and a['who'] in seats:
            active.append(a['who'])
    order = sorted(active, key=lambda p: (seats[p][0] - btn - 1) % 10)
    pos = None
    if len(active) == 2:
        pos = 'BB' if HERO == bbp else 'SB/BTN'
    else:
        if HERO == sbp: pos = 'SB'
        elif HERO == bbp: pos = 'BB'
        else:
            nonblind = [p for p in order if p not in (sbp, bbp)]
            # order starts after button: blinds first, then UTG..BTN
            idx_from_end = len(nonblind) - 1 - nonblind.index(HERO)
            pos = POSNAMES[idx_from_end] if idx_from_end < len(POSNAMES) else 'UTG'
            if idx_from_end == len(nonblind) - 1 and idx_from_end > 0:
                pos = 'UTG'
    # preflop classification
    raises = 0; limpers = 0; hero_first = None; hero_acts = []
    pfr_last = None
    facing_at_first = None
    for a in acts:
        if a['st'] != 'pre': continue
        if a['act'].startswith('posts'): continue
        if a['act'] in ('collected','does not show'): continue
        if a['who'] == HERO:
            hero_acts.append((a['act'], raises, limpers))
            if hero_first is None:
                hero_first = (a['act'], raises, limpers)
        if a['act'] == 'raises':
            raises += 1; pfr_last = a['who']
        elif a['act'] == 'calls' and raises == 0:
            limpers += 1 if a['who'] != HERO else 0
    cat = 'none'
    if hero_first:
        act, r, l = hero_first
        if r == 0:
            if act == 'raises': cat = 'open-raise' if l == 0 else 'iso-raise'
            elif act == 'calls':
                cat = ('SB complete' if pos in ('SB',) and l == 0 else 'open-limp' if l == 0 else 'over-limp')
                if pos == 'SB/BTN': cat = 'HU SB limp'
            elif act == 'checks': cat = 'BB check'
            elif act == 'folds': cat = 'fold unopened'
        elif r == 1:
            if act == 'calls': cat = 'BB defend' if pos == 'BB' else 'flat vs open'
            elif act == 'raises': cat = '3-bet'
            elif act == 'folds': cat = 'fold vs open'
        else:
            if act == 'calls': cat = 'cold-call 3bet+'
            elif act == 'raises': cat = 'cold 4bet+'
            elif act == 'folds': cat = 'fold vs 3bet+'
    vpip = any(a in ('calls', 'raises') for a, _, _ in hero_acts)
    pfr = any(a == 'raises' for a, _, _ in hero_acts)
    faced_3b_after_open = None
    if hero_first and hero_first[0] == 'raises':
        later = hero_acts[1:]
        if later:
            faced_3b_after_open = later[0][0]
    saw_flop = 'flop' in boards and not any(a['who'] == HERO and a['act'] == 'folds' and a['st'] == 'pre' for a in acts)
    hero_folded = any(a['who'] == HERO and a['act'] == 'folds' for a in acts)
    wtsd = ('*** SHOW DOWN' in h) and not hero_folded and saw_flop
    # postflop aggression
    pf = [a for a in acts if a['st'] != 'pre' and a['who'] == HERO]
    aggr = sum(1 for a in pf if a['act'] in ('bets', 'raises'))
    calls = sum(1 for a in pf if a['act'] == 'calls')
    # cbet
    cbet_opp = cbet = None
    if pfr_last == HERO and saw_flop:
        flop = [a for a in acts if a['st'] == 'flop']
        before = []
        for a in flop:
            if a['who'] == HERO:
                if all(b['act'] == 'checks' for b in before):
                    cbet_opp = True; cbet = a['act'] == 'bets'
                break
            before.append(a)
    # all-in EV
    allin_ev = None
    if wtsd and cards and len([p for p in shown if p != HERO]) == 1:
        vill = [shown[p] for p in shown if p != HERO][0]
        last_bet_st = None
        for a in acts:
            if a['act'] in ('bets', 'raises', 'calls'):
                last_bet_st = a['st']
        anyallin = any(a['allin'] for a in acts)
        streets = ['pre', 'flop', 'turn', 'river']
        if anyallin and last_bet_st != 'river':
            bd = boards.get(last_bet_st, []) if last_bet_st != 'pre' else []
            # board at moment of allin = board dealt at that street
            e = equity(cards, vill, bd)
            pot_total = sum(money(x) for x in re.findall(r'collected \$([\d.,]+)', h))
            allin_ev = dict(eq=e, ev_net=e * pot_total - contrib[HERO], street=last_bet_st, vill=vill, pot=pot_total)
    return dict(id=hid, ts=ts, file=os.path.basename(fname), table=table, maxp=maxp, n_active=len(active), sb=sb, bb=bb,
                stack=seats[HERO][1], cards=' '.join(cards or []), pos=pos, cat=cat, vpip=vpip, pfr=pfr,
                f3b=faced_3b_after_open, saw_flop=saw_flop, wtsd=wtsd, won_sd=wtsd and net > 0,
                aggr=aggr, calls=calls, cbet_opp=cbet_opp, cbet=cbet, net=round(net, 2), invested=contrib[HERO],
                allin=allin_ev)


hands = []
for f in sorted(glob.glob(sys.argv[1] + '/*.txt')):
    txt = open(f, encoding='utf-8', errors='replace').read()
    for blk in re.split(r'\n\s*\n', txt):
        if blk.strip().startswith('Hand #'):
            r = parse_hand(blk, f)
            if r: hands.append(r)
hands.sort(key=lambda r: r['ts'])
json.dump(hands, open(sys.argv[2] if len(sys.argv) > 2 else 'hands.json', 'w'), indent=0, default=str)
print(len(hands), 'hands')
