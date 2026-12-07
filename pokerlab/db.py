"""SQLite storage, incremental import and the `doctor` self-check. Source files are only ever read."""
from __future__ import annotations

import sqlite3
from dataclasses import astuple, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .parse_cash import Hand, parse_file

SCHEMA = """
CREATE TABLE IF NOT EXISTS files(
  path TEXT PRIMARY KEY, mtime REAL, size INTEGER, imported_at TEXT);
CREATE TABLE IF NOT EXISTS sessions(
  id INTEGER PRIMARY KEY, file TEXT UNIQUE, table_name TEXT, max_seats INTEGER, sb REAL, bb REAL,
  game_type TEXT CHECK (game_type IN ('cash','mtt')), started_at TEXT, ended_at TEXT, hands INTEGER,
  net REAL, buyins INTEGER, rebuys INTEGER, busted INTEGER, skipped_hands INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS hands(
  id TEXT PRIMARY KEY, session_id INTEGER REFERENCES sessions(id), ts TEXT, max_seats INTEGER,
  n_dealt INTEGER, sb REAL, bb REAL, hero_pos TEXT, hero_cards TEXT, start_stack REAL, invested REAL,
  won REAL, net REAL, net_bb REAL, pf_category TEXT, vpip INTEGER, pfr INTEGER, three_bet_opp INTEGER,
  three_bet INTEGER, faced_3bet_after_open INTEGER, f3b_action TEXT, saw_flop INTEGER, wtsd INTEGER,
  won_sd INTEGER, cbet_opp INTEGER, cbet INTEGER, pf_aggr_actions INTEGER, pf_calls INTEGER,
  river_decision TEXT CHECK (river_decision IN
    ('bet_fold_win','bet_called','called','folded','checked_down','none')),
  allin_street TEXT, allin_equity REAL, allin_ev_net REAL, allin_villain TEXT, allin_pot REAL,
  raw_text TEXT);
CREATE INDEX IF NOT EXISTS hands_session ON hands(session_id, ts);
CREATE TABLE IF NOT EXISTS actions(
  hand_id TEXT REFERENCES hands(id), seq INTEGER, street TEXT, player TEXT, action TEXT,
  amount REAL, to_amount REAL, is_allin INTEGER, PRIMARY KEY (hand_id, seq));
CREATE TABLE IF NOT EXISTS parse_issues(file TEXT, hand_id TEXT, line TEXT);
"""

HAND_COLS = [
    "id", "session_id", "ts", "max_seats", "n_dealt", "sb", "bb", "hero_pos", "hero_cards", "start_stack",
    "invested", "won", "net", "net_bb", "pf_category", "vpip", "pfr", "three_bet_opp", "three_bet",
    "faced_3bet_after_open", "f3b_action", "saw_flop", "wtsd", "won_sd", "cbet_opp", "cbet",
    "pf_aggr_actions", "pf_calls", "river_decision", "allin_street", "allin_equity", "allin_ev_net",
    "allin_villain", "allin_pot", "raw_text"]

EPS = 0.005


def connect(db_path: str | Path) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def utc_iso(ts: str) -> str:
    """ACR 'YYYY/MM/DD HH:MM:SS' (UTC) -> ISO-8601 with Z."""
    return datetime.strptime(ts, "%Y/%m/%d %H:%M:%S").replace(tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Break:
    """Stack-continuity break between two consecutive hands of one session."""
    file: str
    after_hand: str
    hand: str
    expected: float
    actual: float

    @property
    def diff(self) -> float:
        return round(self.actual - self.expected, 2)

    @property
    def kind(self) -> str:
        return "rebuy" if self.diff > 0 else "mismatch"


def continuity(hands: list[tuple[str, float, float]], file: str) -> list[Break]:
    """hands = [(id, start_stack, net)] in time order. Next start should equal previous start + net;
    a jump up is a rebuy."""
    out = []
    for (pid, pstack, pnet), (cid, cstack, _) in zip(hands, hands[1:]):
        expected = round(pstack + pnet, 2)
        if abs(cstack - expected) > EPS:
            out.append(Break(file, pid, cid, expected, cstack))
    return out


@dataclass
class ImportResult:
    files_parsed: int = 0
    files_skipped: int = 0
    hands_added: int = 0
    hands_skipped: int = 0


def _store_file(con: sqlite3.Connection, path: Path, hands: list[Hand], skipped: int) -> int:
    name = path.name
    existing = {r[0] for r in con.execute(
        "SELECT id FROM hands WHERE id IN (%s)" % ",".join("?" * len(hands)), [h.id for h in hands])}
    old = con.execute("SELECT id FROM sessions WHERE file=?", (name,)).fetchone()
    if old:
        ids = [r[0] for r in con.execute("SELECT id FROM hands WHERE session_id=?", (old[0],))]
        con.executemany("DELETE FROM actions WHERE hand_id=?", [(i,) for i in ids])
        con.execute("DELETE FROM hands WHERE session_id=?", (old[0],))
        con.execute("DELETE FROM sessions WHERE id=?", (old[0],))
    con.execute("DELETE FROM parse_issues WHERE file=?", (name,))
    if not hands:
        return 0
    breaks = continuity([(h.id, h.start_stack, h.net) for h in hands], name)
    rebuys = sum(1 for b in breaks if b.kind == "rebuy")
    last = hands[-1]
    first = hands[0]
    cur = con.execute(
        "INSERT INTO sessions(file, table_name, max_seats, sb, bb, game_type, started_at, ended_at, hands, net,"
        " buyins, rebuys, busted, skipped_hands) VALUES (?,?,?,?,?,'cash',?,?,?,?,?,?,?,?)",
        (name, first.table_name, first.max_seats, first.sb, first.bb, utc_iso(first.ts), utc_iso(last.ts),
         len(hands), round(sum(h.net for h in hands), 2), 1 + rebuys, rebuys,
         int(last.start_stack + last.net < 0.01), skipped))
    sid = cur.lastrowid
    added = 0
    for h in hands:
        added += h.id not in existing
        con.execute("DELETE FROM actions WHERE hand_id=?", (h.id,))
        row = {c: getattr(h, c, None) for c in HAND_COLS}
        row.update(session_id=sid, ts=utc_iso(h.ts))
        for k in ("vpip", "pfr", "three_bet_opp", "three_bet", "faced_3bet_after_open", "saw_flop", "wtsd",
                  "won_sd", "cbet_opp", "cbet"):
            row[k] = None if row[k] is None else int(row[k])
        con.execute(f"INSERT OR REPLACE INTO hands({','.join(HAND_COLS)}) VALUES ({','.join('?' * len(HAND_COLS))})",
                    [row[c] for c in HAND_COLS])
        con.executemany("INSERT INTO actions VALUES (?,?,?,?,?,?,?,?)",
                        [(h.id, *astuple(a)[:6], int(a.is_allin)) for a in h.actions])
        con.executemany("INSERT INTO parse_issues VALUES (?,?,?)", [(name, h.id, ln) for ln in h.unparsed])
    return added


def import_dir(con: sqlite3.Connection, hh_dir: str | Path, hero: str) -> ImportResult:
    """Incremental import: re-parse only new or changed files (by mtime + size); dedupe hands by id."""
    res = ImportResult()
    for path in sorted(Path(hh_dir).expanduser().glob("*.txt")):
        st = path.stat()
        row = con.execute("SELECT mtime, size FROM files WHERE path=?", (str(path),)).fetchone()
        if row and row["mtime"] == st.st_mtime and row["size"] == st.st_size:
            res.files_skipped += 1
            continue
        hands, skipped = parse_file(path, hero)
        with con:
            res.hands_added += _store_file(con, path, hands, skipped)
            con.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?)",
                        (str(path), st.st_mtime, st.st_size,
                         datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))
        res.files_parsed += 1
        res.hands_skipped += skipped
    return res


@dataclass
class DoctorReport:
    sessions: list[dict] = field(default_factory=list)
    breaks: list[Break] = field(default_factory=list)
    unparsed: list[tuple[str, str, str]] = field(default_factory=list)
    total_hands: int = 0
    total_net: float = 0.0
    skipped_hands: int = 0

    @property
    def mismatches(self) -> list[Break]:
        return [b for b in self.breaks if b.kind == "mismatch"]

    @property
    def ok(self) -> bool:
        return not self.mismatches and not self.unparsed


def doctor(con: sqlite3.Connection) -> DoctorReport:
    rep = DoctorReport()
    for s in con.execute("SELECT * FROM sessions ORDER BY started_at"):
        hands = con.execute("SELECT id, start_stack, net FROM hands WHERE session_id=? ORDER BY ts, id",
                            (s["id"],)).fetchall()
        rep.breaks += continuity([tuple(r) for r in hands], s["file"])
        rep.sessions.append(dict(s))
        rep.skipped_hands += s["skipped_hands"] or 0
    rep.unparsed = [tuple(r) for r in con.execute("SELECT file, hand_id, line FROM parse_issues")]
    rep.total_hands = con.execute("SELECT COUNT(*) FROM hands").fetchone()[0]
    rep.total_net = round(con.execute("SELECT COALESCE(SUM(net),0) FROM hands").fetchone()[0], 2)
    return rep


def format_doctor(rep: DoctorReport) -> str:
    out = [f"{'session':<34} {'hands':>5} {'net':>8} {'rebuys':>6}"]
    for s in rep.sessions:
        out.append(f"{s['table_name'][:20] + ' ' + s['started_at'][:10]:<34} {s['hands']:>5} "
                   f"{s['net']:>+8.2f} {s['rebuys']:>6}")
    out.append(f"\nTotal: {rep.total_hands} hands, net {rep.total_net:+.2f}, "
               f"{rep.skipped_hands} hand blocks skipped (hero not seated)")
    out.append(f"Continuity: {len(rep.breaks)} break(s), {len(rep.mismatches)} mismatch(es)")
    for b in rep.breaks:
        out.append(f"  [{b.kind}] {b.file}: after #{b.after_hand} expected ${b.expected:.2f}, "
                   f"#{b.hand} starts ${b.actual:.2f} ({b.diff:+.2f})")
    out.append(f"Unparsed lines: {len(rep.unparsed)}")
    for f, hid, ln in rep.unparsed[:20]:
        out.append(f"  #{hid} ({f}): {ln}")
    out.append("OK" if rep.ok else "PROBLEMS FOUND")
    return "\n".join(out)
