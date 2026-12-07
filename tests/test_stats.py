"""Phase 2 acceptance: stats engine + leak checks over the fixture DB (SPEC §3)."""
import json
from pathlib import Path

import pytest

from pokerlab import db, stats
from pokerlab.config import Config

HERE = Path(__file__).parent
FIXTURES = HERE / "fixtures"
EXPECTED = json.loads((HERE / "expected.json").read_text())
HERO = EXPECTED["hero"]


@pytest.fixture(scope="module")
def con(tmp_path_factory):
    c = db.connect(tmp_path_factory.mktemp("db") / "pokerlab.db")
    db.import_dir(c, FIXTURES, HERO)
    yield c
    c.close()


@pytest.fixture(scope="module")
def cfg():
    return Config(hero=HERO)


@pytest.fixture(scope="module")
def leak_map(con, cfg):
    return {l["key"]: l for l in stats.leaks(con, None, cfg)}


# ---------------------------------------------------------------- SPEC acceptance

def test_acceptance_preflop(con):
    pre = stats.preflop(con)
    assert pre["vpip"] == pytest.approx(50, abs=1)
    assert pre["pfr"] == pytest.approx(29, abs=1)


def test_acceptance_postflop(con):
    post = stats.postflop(con)
    assert post["wsd"] == pytest.approx(30, abs=1)
    assert (post["cbet_n"], post["cbet_opp"]) == (26, 55)


def test_acceptance_river_calls(con):
    called = {r["decision"]: r for r in stats.river_decisions(con)}["called"]
    assert called["count"] == 5
    assert called["net"] == pytest.approx(-15.66, abs=0.005)


# ---------------------------------------------------------------- KPIs and tables

def test_kpis_match_phase1_totals(con):
    k = stats.kpis(con)
    assert k["hands"] == EXPECTED["total_hands"]
    assert k["net"] == pytest.approx(EXPECTED["total_net_usd"], abs=0.005)
    assert k["sessions"] == len(EXPECTED["sessions"])
    assert k["bb100"] == pytest.approx(100 * k["net_bb"] / k["hands"], abs=0.01)
    # all-in adjustment swaps net for EV net on exactly the logged all-ins
    log = stats.allin_log(con)
    assert len(log) == len(EXPECTED["allin_showdowns"])
    assert k["allin_adj_net"] == pytest.approx(k["net"] - sum(a["luck"] for a in log), abs=0.01)
    assert k["busts"] >= 3


def test_preflop_rates_in_range(con):
    pre = stats.preflop(con)
    for key in ("three_bet", "limp", "cold_call", "fold_to_3bet"):
        assert 0 <= pre[key] <= 100, key
    assert pre["three_bet"] == pytest.approx(100 * pre["three_bet_n"] / pre["three_bet_opp"], abs=0.1)


def test_postflop_af(con):
    post = stats.postflop(con)
    assert post["af"] > 0
    assert post["wtsd"] == pytest.approx(100 * post["showdowns"] / post["saw_flop"], abs=0.1)


def test_tables_partition_totals(con):
    k = stats.kpis(con)
    for table in (stats.by_position(con), stats.by_category(con)):
        assert sum(r.get("hands", r.get("count")) for r in table) == k["hands"]
        assert sum(r["net"] for r in table) == pytest.approx(k["net"], abs=0.02)


# ---------------------------------------------------------------- filters

def test_filters_partition(con):
    total = stats.kpis(con)["hands"]
    fmt = sum(stats.kpis(con, stats.Filter(fmt=f))["hands"] for f in stats.FORMATS)
    assert fmt == total
    stakes = sum(stats.kpis(con, stats.Filter(stake=bb))["hands"] for bb in (0.05, 0.10))
    assert stakes == total
    assert stats.kpis(con, stats.Filter(stake=0.05))["hands"] == 109          # Dunwoody 2NL/5NL
    assert stats.kpis(con, stats.Filter(game_type="cash"))["hands"] == total
    assert stats.kpis(con, stats.Filter(game_type="mtt"))["hands"] == 0


def test_filter_position_and_dates(con):
    btn = stats.Filter(position="BTN")
    assert stats.kpis(con, btn)["hands"] == {r["position"]: r for r in stats.by_position(con)}["BTN"]["hands"]
    assert {r["position"] for r in stats.by_position(con, btn)} == {"BTN"}
    # dates are UTC: the Benham file is named 2026-11-12 (local) but its hands are on 2026-11-13 UTC
    day = stats.Filter(date_from="2026-11-13", date_to="2026-11-13")
    benham = EXPECTED["sessions"][0]
    assert "Benham" in benham["file"]
    assert stats.kpis(con, day)["hands"] == benham["hands"]
    early = stats.kpis(con, stats.Filter(date_to="2026-11-20"))["hands"]
    late = stats.kpis(con, stats.Filter(date_from="2026-11-21"))["hands"]
    assert early + late == EXPECTED["total_hands"]


def test_summary_bundle(con, cfg):
    s = stats.summary(con, None, cfg)
    assert set(s) >= {"kpis", "preflop", "postflop", "by_position", "by_category", "river", "allin", "leaks",
                      "targets"}
    assert s["targets"]["threebet"] in ("green", "amber", "red")


def test_target_status():
    assert stats.target_status(18, [16, 22]) == "green"
    assert stats.target_status(24, [16, 22]) == "amber"
    assert stats.target_status(50, [16, 22]) == "red"
    assert stats.target_status(None, [16, 22]) is None


# ---------------------------------------------------------------- helpers

def test_combo_key():
    assert stats.combo_key("Kh 2s") == "K2o"
    assert stats.combo_key("2s Kh") == "K2o"
    assert stats.combo_key("Ah Kh") == "AKs"
    assert stats.combo_key("7c 7d") == "77"


def test_parse_range():
    r = stats.parse_range("QQ+, A9s+, KTo+, 76s, AK, 22-44")
    assert {"QQ", "KK", "AA"} <= r and "JJ" not in r
    assert {"A9s", "ATs", "AKs"} <= r and "A8s" not in r and "A9o" not in r
    assert {"KTo", "KJo", "KQo"} <= r and "K9o" not in r and "KTs" not in r
    assert {"76s", "AKo", "AKs", "22", "33", "44"} <= r and "55" not in r
    assert len(stats.parse_range("22+")) == 13
    assert len(stats.parse_range(stats.DEFAULT_BB_DEFEND)) > 60


def test_offsuit_non_broadway():
    assert stats.offsuit_non_broadway("Kh 2s")
    assert not stats.offsuit_non_broadway("Kh Js")      # broadway
    assert not stats.offsuit_non_broadway("9h 8h")      # suited
    assert not stats.offsuit_non_broadway("7c 7d")      # pair


def test_replay_pot_fraction(con):
    # 2800000023: hero opens 0.28, BB calls, SB dead 0.05 -> pot 0.61; BB bets 1.16 on the river, hero calls.
    acts = con.execute("SELECT * FROM actions WHERE hand_id='2800000023' ORDER BY seq").fetchall()
    rep = stats.replay(acts)
    bet = next(a for a in rep if a["street"] == "river" and a["action"] == "bets")
    assert bet["pot_before"] == pytest.approx(0.61, abs=0.005)
    assert stats.river_call_fracs(rep, HERO) == [pytest.approx(1.16 / 0.61, abs=0.01)]
    assert stats.flop_players(rep) == {HERO, "Villain010"}


# ---------------------------------------------------------------- leaks

def test_leaks_shape_and_impact(con, cfg):
    rows = {r["id"]: r for r in stats.hands(con)}
    out = stats.leaks(con, None, cfg)
    assert [l["n"] for l in out] == [1, 2, 3, 4, 5, 6, 7, 8, 8]
    for l in out:
        assert l["count"] == len(l["hand_ids"]) == len(set(l["hand_ids"]))
        assert set(l["hand_ids"]) <= set(rows)
        if l["key"] not in ("busted_sessions", "tilt"):
            assert l["impact"] == pytest.approx(sum(rows[i]["net"] for i in l["hand_ids"]), abs=0.01)


def test_leak_river_calls_subset(con, leak_map):
    called = {r["decision"]: r for r in stats.river_decisions(con)}["called"]
    big = leak_map["river_call_big"]
    assert 0 < big["count"] <= 5 + 4           # river calls can also be followed by a later fold/raise
    assert "2800000023" in big["hand_ids"]      # 190% pot call
    assert set(big["hand_ids"]) & set(called["hand_ids"])


def test_leak_preflop_categories(con, leak_map):
    cats = {r["category"]: r["count"] for r in stats.by_category(con)}
    assert leak_map["limps"]["count"] == cats["open-limp"] + cats["over-limp"] + cats["SB complete"]
    rows = stats.hands(con)
    assert leak_map["cold_call"]["count"] == sum(
        r["pf_category"] in ("flat vs open", "cold-call 3bet+") and r["hero_pos"] != "BB" for r in rows)
    assert 0 < leak_map["bb_defend_wide"]["count"] < cats["BB defend"]
    for hid in leak_map["call_3bet_offsuit"]["hand_ids"]:
        r = next(x for x in rows if x["id"] == hid)
        assert stats.offsuit_non_broadway(r["hero_cards"])


def test_leak_bb_defend_configurable(con):
    everything = Config(hero=HERO, leaks={"bb_defend_range": "22+, A2+, K2+, Q2+, J2+, T2+, 92+, 82+, 72+, 62+, 52+,"
                                                             " 42+, 32"})
    wide = {l["key"]: l for l in stats.leaks(con, None, everything)}
    assert wide["bb_defend_wide"]["count"] == 0


def test_leak_missed_cbet_and_bluffs(con, leak_map):
    rows = {r["id"]: r for r in stats.hands(con)}
    post = stats.postflop(con)
    assert 0 < leak_map["missed_cbet"]["count"] <= post["cbet_opp"] - post["cbet_n"]
    assert all(rows[i]["cbet_opp"] and not rows[i]["cbet"] for i in leak_map["missed_cbet"]["hand_ids"])
    assert all(rows[i]["river_decision"] == "bet_called" and rows[i]["net"] < 0
               for i in leak_map["river_bluff_called"]["hand_ids"])


def test_leak_busted_sessions(con, leak_map):
    busted = {r[0] for r in con.execute("SELECT s.file FROM sessions s WHERE busted = 1")}
    assert leak_map["busted_sessions"]["count"] == len(busted) == 3
    assert leak_map["busted_sessions"]["impact"] == pytest.approx(-30.0, abs=0.01)


def test_tilt_none_in_fixtures(leak_map):
    t = leak_map["tilt"]
    assert t["count"] == 0
    assert len(t["details"]) == 5 and not any(d["flagged"] for d in t["details"])


def test_tilt_synthetic(tmp_path, cfg):
    """A 40bb loss followed by 20 VPIP hands in a session that is otherwise tight is flagged."""
    c = db.connect(tmp_path / "t.db")
    c.execute("INSERT INTO sessions(id, file, table_name, max_seats, sb, bb, game_type, hands, net, busted)"
              " VALUES (1, 'x.txt', 'T', 6, 0.05, 0.1, 'cash', 61, 0, 0)")
    for i in range(61):
        loss = i == 20
        vpip = int(loss or 21 <= i <= 40)
        net = -4.0 if loss else 0.0
        c.execute("INSERT INTO hands(id, session_id, ts, max_seats, sb, bb, hero_pos, hero_cards, start_stack,"
                  " net, net_bb, pf_category, vpip, pfr) VALUES (?,1,?,6,0.05,0.1,'BTN','Ah Kd',10,?,?,'none',?,0)",
                  (f"h{i:03d}", f"2026-12-01T00:{i:02d}:00Z", net, net / 0.1, vpip))
    t = {l["key"]: l for l in stats.leaks(c, None, cfg)}["tilt"]
    assert t["hand_ids"] == ["h020"]
    assert t["details"][0]["vpip_after"] == 100.0
    assert t["details"][0]["vpip_session"] == pytest.approx(100 * 21 / 61, abs=0.1)


# ---------------------------------------------------------------- Phase 3 additions

def test_filter_session_id(con):
    for sid, n, net in con.execute("SELECT id, hands, net FROM sessions"):
        k = stats.kpis(con, stats.Filter(session_id=sid))
        assert k["hands"] == n
        assert k["net"] == pytest.approx(net, abs=0.01)
        assert k["sessions"] == 1


def test_leak_membership(con, cfg, leak_map):
    m = stats.leak_membership(con, cfg)
    for key, flag in leak_map.items():
        assert {h for h, ks in m.items() if key in ks} == set(flag["hand_ids"])
    assert all(ks for ks in m.values())
