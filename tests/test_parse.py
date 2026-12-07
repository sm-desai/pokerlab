"""Phase 1 acceptance: parser + DB against tests/expected.json (SPEC §3)."""
import json
import os
import shutil
from collections import defaultdict
from pathlib import Path

import pytest

from pokerlab import cli, db, guard
from pokerlab.parse_cash import parse_hand

HERE = Path(__file__).parent
FIXTURES = HERE / "fixtures"
EXPECTED = json.loads((HERE / "expected.json").read_text())
HERO = EXPECTED["hero"]


@pytest.fixture(scope="module")
def con(tmp_path_factory):
    c = db.connect(tmp_path_factory.mktemp("db") / "pokerlab.db")
    res = db.import_dir(c, FIXTURES, HERO)
    assert res.files_parsed == len(EXPECTED["sessions"])
    yield c
    c.close()


def test_total_hands_and_net(con):
    n, net = con.execute("SELECT COUNT(*), SUM(net) FROM hands").fetchone()
    assert n == EXPECTED["total_hands"]
    assert round(net, 2) == pytest.approx(EXPECTED["total_net_usd"], abs=0.005)


def test_session_nets(con):
    got = {r["file"]: r for r in con.execute("SELECT * FROM sessions")}
    assert set(got) == {s["file"] for s in EXPECTED["sessions"]}
    for s in EXPECTED["sessions"]:
        assert got[s["file"]]["hands"] == s["hands"], s["file"]
        assert got[s["file"]]["net"] == pytest.approx(s["net_usd"], abs=0.005), s["file"]
        assert got[s["file"]]["game_type"] == "cash"


@pytest.mark.parametrize("spot", EXPECTED["spot_checks"], ids=lambda s: s["hand_id"])
def test_spot_checks(con, spot):
    h = con.execute("SELECT hero_cards, net FROM hands WHERE id=?", (spot["hand_id"],)).fetchone()
    assert h["hero_cards"] == spot["hero_cards"]
    assert h["net"] == pytest.approx(spot["net_usd"], abs=0.005)


@pytest.mark.parametrize("sd", EXPECTED["allin_showdowns"], ids=lambda s: s["hand_id"])
def test_allin_showdowns(con, sd):
    h = con.execute("SELECT * FROM hands WHERE id=?", (sd["hand_id"],)).fetchone()
    assert h["hero_cards"] == sd["hero"]
    assert h["allin_villain"] == sd["villain"]
    assert h["allin_street"] == sd["street"]
    assert h["net"] == pytest.approx(sd["net_usd"], abs=0.005)
    assert h["allin_equity"] == pytest.approx(sd["hero_equity_approx"], abs=0.02)


def test_exactly_the_expected_allins(con):
    ids = {r[0] for r in con.execute("SELECT id FROM hands WHERE allin_street IS NOT NULL")}
    assert ids == {s["hand_id"] for s in EXPECTED["allin_showdowns"]}


def test_allin_adjusted_total(con):
    net, ev_minus_net = con.execute(
        "SELECT SUM(net), SUM(CASE WHEN allin_ev_net IS NULL THEN 0 ELSE allin_ev_net - net END) FROM hands"
    ).fetchone()
    assert net + ev_minus_net == pytest.approx(EXPECTED["allin_adjusted_total_usd_approx"], abs=0.5)


def test_doctor_only_known_rebuy(con):
    rep = db.doctor(con)
    assert rep.mismatches == []
    assert rep.unparsed == []
    assert len(rep.breaks) == 1
    b = rep.breaks[0]
    assert "Dunwoody" in b.file and b.after_hand == "2800000282"
    assert b.kind == "rebuy" and b.diff == pytest.approx(5.00)
    s = con.execute("SELECT rebuys, buyins FROM sessions WHERE file=?", (b.file,)).fetchone()
    assert (s["rebuys"], s["buyins"]) == (1, 2)
    assert con.execute("SELECT SUM(rebuys) FROM sessions").fetchone()[0] == 1


def test_hand_fields_valid(con):
    decisions = {r[0] for r in con.execute("SELECT DISTINCT river_decision FROM hands")}
    assert decisions <= {"bet_fold_win", "bet_called", "called", "folded", "checked_down", "none"}
    assert con.execute("SELECT COUNT(*) FROM hands WHERE ts NOT LIKE '____-__-__T__:__:__Z'").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM hands WHERE three_bet=1 AND three_bet_opp=0").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM hands WHERE pfr=1 AND vpip=0").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM actions").fetchone()[0] > 542 * 3


def test_incremental_reimport_is_noop(con):
    before = con.execute("SELECT COUNT(*) FROM hands").fetchone()[0]
    res = db.import_dir(con, FIXTURES, HERO)
    assert (res.files_parsed, res.files_skipped, res.hands_added) == (0, len(EXPECTED["sessions"]), 0)
    assert con.execute("SELECT COUNT(*) FROM hands").fetchone()[0] == before


def test_changed_file_reimports_without_duplicates(tmp_path):
    src = sorted(FIXTURES.glob("*.txt"))[0]
    hh = tmp_path / "hh"
    hh.mkdir()
    shutil.copy2(src, hh / src.name)
    c = db.connect(tmp_path / "x.db")
    first = db.import_dir(c, hh, HERO)
    os.utime(hh / src.name, (1, 1))           # mtime change -> re-parse
    second = db.import_dir(c, hh, HERO)
    assert second.files_parsed == 1 and second.hands_added == 0
    assert c.execute("SELECT COUNT(*) FROM hands").fetchone()[0] == first.hands_added
    assert c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1


def test_crlf_and_blank_lines_with_whitespace(tmp_path):
    src = FIXTURES / "HH20261130 CASHID-G10000011T1 TN-Dunwoody GAMETYPE-Hold'em LIMIT-no CUR-REAL OND-F BUYIN-0 MIN-2 MAX-5.txt"
    text = src.read_text().replace("\r\n", "\n").replace("\n\n", "\n   \n").replace("\n", "\r\n")
    hh = tmp_path / "hh"
    hh.mkdir()
    (hh / src.name).write_text(text, newline="")
    c = db.connect(tmp_path / "x.db")
    db.import_dir(c, hh, HERO)
    exp = next(s for s in EXPECTED["sessions"] if s["file"] == src.name)
    n, net = c.execute("SELECT COUNT(*), SUM(net) FROM hands").fetchone()
    assert n == exp["hands"] and round(net, 2) == pytest.approx(exp["net_usd"])


def test_hero_not_seated_is_skipped():
    hand = ("Hand #1 - Holdem (No Limit) - $0.05/$0.10 - 2026/12/01 03:20:02 UTC\n"
            "T 6-max Seat #1 is the button\nSeat 1: a ($10.00)\nSeat 2: b ($10.00)\n*** HOLE CARDS ***\n")
    assert parse_hand(hand, "f.txt", HERO) is None


# --- guard -------------------------------------------------------------------

def test_guard_detects_acr():
    names = ["ACR", "AmericasCardroom", "ACR Poker"]
    assert guard.acr_running(names, ["/Applications/ACR Poker.app/Contents/MacOS/launcher"])
    assert guard.acr_running(names, ["/Applications/Foo.app/Contents/MacOS/AmericasCardroom"])
    assert not guard.acr_running(names, ["/usr/bin/zsh", "/Applications/Acrobat Reader.app/Contents/MacOS/AdobeReader"])


def test_cli_exits_when_acr_running(monkeypatch, capsys, tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'hero = "{HERO}"\nhh_dir = "{FIXTURES}"\ndb_path = "{tmp_path / "p.db"}"\n'
                   'acr_process_names = ["ACR"]\n')
    monkeypatch.setattr(guard, "running_processes", lambda: ["/Applications/ACR.app/Contents/MacOS/ACR"])
    with pytest.raises(SystemExit) as e:
        cli.main(["--config", str(cfg), "import"])
    assert e.value.code == 1
    assert guard.MESSAGE in capsys.readouterr().err
    assert not (tmp_path / "p.db").exists()


def test_cli_import_and_doctor(monkeypatch, capsys, tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'hero = "{HERO}"\nhh_dir = "{FIXTURES}"\ndb_path = "{tmp_path / "p.db"}"\n')
    monkeypatch.setattr(guard, "running_processes", lambda: [])
    assert cli.main(["--config", str(cfg), "import"]) == 0
    assert cli.main(["--config", str(cfg), "doctor"]) == 0
    out = capsys.readouterr().out
    assert "542 hands" in out and "0 mismatch(es)" in out and "[rebuy]" in out
