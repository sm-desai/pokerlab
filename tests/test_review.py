"""Phase 4 acceptance: the review packet written by `pokerlab review` (SPEC §3 Phase 4, §7)."""
import json
from pathlib import Path

import pytest

from pokerlab import cli, db, guard, review, stats
from pokerlab.config import Config

HERE = Path(__file__).parent
FIXTURES = HERE / "fixtures"
HERO = json.loads((HERE / "expected.json").read_text())["hero"]
DESOTO = next(p.name for p in FIXTURES.iterdir() if "TN-DeSoto" in p.name)
ACCEPT = ("2800000542", "2800000510", "2800000536")


@pytest.fixture(scope="module")
def con(tmp_path_factory):
    c = db.connect(tmp_path_factory.mktemp("db") / "pokerlab.db")
    db.import_dir(c, FIXTURES, HERO)
    yield c
    c.close()


@pytest.fixture(scope="module")
def cfg(tmp_path_factory):
    return Config(hero=HERO, out_dir=tmp_path_factory.mktemp("out"))


@pytest.fixture(scope="module")
def packet(con, cfg):
    path = review.write_review(con, cfg, DESOTO, 10)
    return path, path.read_text(encoding="utf-8")


def test_acceptance_desoto(packet):
    path, text = packet
    assert path.name == "review_20261204.md"
    for hid in ACCEPT:
        assert f"#{hid} " in text
    assert len(text.split()) < 3000


def test_ends_with_closing_question(packet):
    assert packet[1].rstrip("\n").splitlines()[-1] == review.CLOSING


def test_header_kpis_and_top3_leaks(con, packet):
    text = packet[1]
    assert "45 hands" in text and "net −$10.00" in text and "busts 1" in text
    flags = text.split("Biggest leak flags:\n")[1].split("\n\n")[0].splitlines()
    assert len(flags) == 3
    assert flags[0].startswith("- Sessions that ended in a bust")
    assert "River bets called and lost" in flags[1]


def test_notation_bust_hand(con):
    hand = dict(con.execute("SELECT * FROM hands WHERE id = '2800000542'").fetchone())
    acts = con.execute("SELECT * FROM actions WHERE hand_id = ? ORDER BY seq", (hand["id"],)).fetchall()
    assert review.notate(hand, hand["raw_text"], acts, HERO, ["bust"]) == [
        "#2800000542 · 6-max 10NL · BB · 3dAc · 54bb eff · vs UTG · net −$5.43 · why: bust",
        "PRE  UTG 2.5x, folds, H call",
        "FLOP Ah Qs 3h (0.53)  H b.41, V c",
        "TURN 9d (1.31)        H b1.02, V c",
        "RIV  3s (3.24)        H jam 3.75, V c  → V 9h9c full house",
    ]


def test_notation_multiway_stops_at_hero_fold(con):
    hand = dict(con.execute("SELECT * FROM hands WHERE id = '2800000536'").fetchone())
    acts = con.execute("SELECT * FROM actions WHERE hand_id = ? ORDER BY seq", (hand["id"],)).fetchall()
    lines = review.notate(hand, hand["raw_text"], acts, HERO)
    assert lines[1:] == ["PRE  UTG 2.5x, folds, SB 7.5x, H call, UTG call",
                         "FLOP Ks 2d 6s (2.14)  SB b1.07, H f"]


def test_selection_ranking(con):
    sid = review.resolve_sessions(con, DESOTO)[0]["id"]
    picked = review.select_hands(con, [sid], HERO, 10)
    assert len(picked) == 10 and len({r["id"] for r, _ in picked}) == 10
    assert picked[0][0]["id"] == "2800000542" and picked[0][1][0] == "bust"
    assert [r["id"] for r, _ in review.select_hands(con, [sid], HERO, 3)][0] == "2800000542"
    assert review.select_hands(con, [sid], HERO, 0) == []


def test_resolve_sessions(con):
    latest = review.resolve_sessions(con, "latest")
    assert len(latest) == 1 and latest[0]["table_name"] == "DeSoto"
    assert [s["table_name"] for s in review.resolve_sessions(con, str(FIXTURES / DESOTO))] == ["DeSoto"]
    assert [s["table_name"] for s in review.resolve_sessions(con, "desoto")] == ["DeSoto"]
    day = review.resolve_sessions(con, "2026-12-02")       # local file-name date, three tables
    assert {s["table_name"] for s in day} == {"Pineville", "Hillsborough", "Yorkville"}
    assert review.resolve_sessions(con, "20261204")[0]["table_name"] == "DeSoto"
    with pytest.raises(review.ReviewError):
        review.resolve_sessions(con, "HH2026")            # ambiguous
    with pytest.raises(review.ReviewError):
        review.resolve_sessions(con, "1999-01-01")


def test_date_packet_covers_all_sessions(con, cfg):
    sessions = review.resolve_sessions(con, "2026-12-02")
    text = review.render(con, sessions, cfg, 5)
    n = stats.kpis(con, stats.Filter(session_ids=tuple(s["id"] for s in sessions)))["hands"]
    assert f"{n} hands" in text and "3 session(s)" in text
    assert text.count("\n#28") <= 5 and len(text.split()) < 3000


def test_word_cap_drops_hands(con, cfg, monkeypatch):
    sessions = review.resolve_sessions(con, DESOTO)
    monkeypatch.setattr(review, "MAX_WORDS", 400)
    text = review.render(con, sessions, cfg, 10)
    assert len(text.split()) <= 400 and "#2800000542 " in text


def test_cli_review(monkeypatch, capsys, tmp_path):
    cfgf = tmp_path / "config.toml"
    cfgf.write_text(f'hero = "{HERO}"\nhh_dir = "{FIXTURES}"\ndb_path = "{tmp_path / "p.db"}"\n'
                    f'out_dir = "{tmp_path / "out"}"\n')
    monkeypatch.setattr(guard, "running_processes", lambda: [])
    assert cli.main(["--config", str(cfgf), "review"]) == 1          # empty DB
    assert "pokerlab import" in capsys.readouterr().out
    assert cli.main(["--config", str(cfgf), "import"]) == 0
    assert cli.main(["--config", str(cfgf), "review", "--session", "latest", "--max", "5"]) == 0
    assert "review_20261204.md" in capsys.readouterr().out
    text = (tmp_path / "out" / "review_20261204.md").read_text(encoding="utf-8")
    assert text.count("\n#28") == 5
