import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import collect as C

T0 = datetime(2026, 11, 27, 16, 0, tzinfo=timezone.utc)  # 19:00 MSK typ. :00 kickoff


def test_scheduled_slot():
    assert C.scheduled_slot(datetime(2026, 11, 27, 14, 3, 10, tzinfo=timezone.utc)) == \
        datetime(2026, 11, 27, 14, 3, tzinfo=timezone.utc)
    # 14:17 — предыдущий слот 14:03, не 14:18
    assert C.scheduled_slot(datetime(2026, 11, 27, 14, 17, 0, tzinfo=timezone.utc)).minute == 3
    # ровно 14:18
    assert C.scheduled_slot(datetime(2026, 11, 27, 14, 18, 0, tzinfo=timezone.utc)).minute == 18
    # 15:01 — слот 14:48 предыдущего часа
    slot = C.scheduled_slot(datetime(2026, 11, 27, 15, 1, 0, tzinfo=timezone.utc))
    assert slot == datetime(2026, 11, 27, 14, 48, tzinfo=timezone.utc)


def _mu(pid, home, away, start, league="L"):
    return {"id": pid, "type": "matchup", "parentId": None, "isLive": False, "units": "Regular",
            "startTime": start, "league": {"name": league},
            "participants": [{"alignment": "home", "name": home}, {"alignment": "away", "name": away}]}


def _ml(pid, h, d, a):
    return {"matchupId": pid, "type": "moneyline", "period": 0, "status": "open",
            "prices": [{"designation": "home", "price": h}, {"designation": "draw", "price": d},
                       {"designation": "away", "price": a}]}


def _ah(pid, pts, h, a):
    return {"matchupId": pid, "type": "spread", "period": 0, "status": "open",
            "prices": [{"designation": "home", "price": h, "points": pts},
                       {"designation": "away", "price": a, "points": -pts}]}


def _tot(pid, pts, o, u):
    return {"matchupId": pid, "type": "total", "period": 0, "status": "open",
            "prices": [{"designation": "over", "price": o, "points": pts},
                       {"designation": "under", "price": u, "points": pts}]}


def _btts_special(sid, parent, yes_id, no_id, desc="Both Teams To Score?", period=0, live=False):
    return {
        "id": sid, "type": "special", "parentId": parent, "isLive": live, "units": "Regular",
        "special": {"category": "Team Props", "description": desc},
        "periods": [{"period": period, "status": "open"}],
        "participants": [
            {"id": yes_id, "name": "Yes", "alignment": "neutral"},
            {"id": no_id, "name": "No", "alignment": "neutral"},
        ],
    }


def _btts_market(sid, yes_id, no_id, yes_price, no_price, period=0, status=None):
    # No идёт первым: пара читается по имени участника, не по порядку цен.
    market = {
        "matchupId": sid, "type": "moneyline", "period": period, "key": f"s;{period};m",
        "prices": [
            {"participantId": no_id, "price": no_price},
            {"participantId": yes_id, "price": yes_price},
        ],
        "limits": [{"amount": 100, "type": "maxRiskStake"}],
    }
    if status is not None:
        market["status"] = status
    return market


def test_parse_filters_live_and_started():
    start_soon = C.iso(T0 + timedelta(hours=2))
    start_old = C.iso(T0 - timedelta(hours=2))
    mu = [
        _mu(1, "A", "B", start_soon),
        {**_mu(2, "C", "D", start_soon), "isLive": True},
        _mu(3, "E", "F", start_old),
        {**_mu(4, "G", "H", start_soon), "units": "Corners", "parentId": 1},
    ]
    mk = [_ml(1, 2.1, 3.4, 3.5), _ml(2, 1.8, 3.6, 4.2), _ml(3, 2.0, 3.3, 3.8),
          _ah(1, -0.5, 1.95, 1.95), _tot(1, 2.5, 1.90, 2.00)]
    snap = C.parse_snapshot(mu, mk, T0)
    ids = [e["id"] for e in snap["events"]]
    assert ids == [1]
    ev = snap["events"][0]
    assert ev["x12"] == [2.1, 3.4, 3.5]
    assert ev["ah"][0][0] == -0.5
    assert ev["tot"][0] == [2.5, 1.9, 2.0]
    assert "btts" not in ev


def test_american_odds_and_missing_markets():
    start = C.iso(T0 + timedelta(hours=1))
    mu = [_mu(9, "X", "Y", start)]
    mk = [_ml(9, -150, 280, 400)]  # american home, decimal draw/away (>=100 → american)
    snap = C.parse_snapshot(mu, mk, T0)
    ev = snap["events"][0]
    assert abs(ev["x12"][0] - (1 + 100/150)) < 1e-3


def test_closing_prefers_closer_and_keeps_15_30_if_needed():
    ev = {"id": 10, "lg": "L", "h": "A", "a": "B", "start": C.iso(T0),
          "x12": [2.0, 3.4, 3.8], "ah": [[-1.0, 1.9, 2.0]], "tot": [[2.5, 1.95, 1.95]]}
    far = C.closing_candidate(ev, T0 - timedelta(minutes=27))   # 15-30
    mid = C.closing_candidate(ev, T0 - timedelta(minutes=12))   # 0-15
    near = C.closing_candidate(ev, T0 - timedelta(minutes=4))
    none = C.closing_candidate(ev, T0 - timedelta(minutes=42))
    after = C.closing_candidate(ev, T0 + timedelta(minutes=1))
    at = C.closing_candidate(ev, T0)
    assert none is None and after is None and at is None
    assert far["window"] == "15-30" and mid["window"] == "0-15"
    kept = C.better_closing(mid, far)
    assert kept["close_min_before"] == mid["close_min_before"]
    kept2 = C.better_closing(near, mid)
    assert kept2["close_min_before"] == near["close_min_before"]
    # более далёкий не затирает близкий
    assert C.better_closing(far, mid) is mid


def test_merge_purges_old(tmp_path):
    ev_old = {"id": 1, "start": C.iso(T0 - timedelta(days=5)), "x12": [2.0, 3.2, 3.6],
              "h": "O", "a": "P", "lg": "L"}
    ev_new = {"id": 2, "start": C.iso(T0 + timedelta(minutes=10)), "x12": [1.8, 3.6, 4.2],
              "h": "A", "a": "B", "lg": "L"}
    prev = [C.closing_candidate({**ev_old, "start": C.iso(T0 - timedelta(days=5) + timedelta(minutes=10))},
                                T0 - timedelta(days=5)) or {"id": 1, "start": ev_old["start"],
                                                            "close_min_before": 10, "close_ts": C.iso(T0 - timedelta(days=5))}]
    # force old start
    prev = [{"id": 1, "start": ev_old["start"], "close_min_before": 8, "close_ts": ev_old["start"]}]
    out = C.merge_closings(prev, [ev_new], T0)
    ids = [r["id"] for r in out]
    assert 2 in ids and 1 not in ids
    assert out[0]["window"] == "0-15"


def test_run_writes_files(tmp_path):
    start = C.iso(T0 + timedelta(minutes=12))
    mu = [_mu(5, "Home", "Away", start, "England - Premier League")]
    mk = [_ml(5, 2.2, 3.3, 3.4), _tot(5, 2.5, 1.91, 1.99)]
    started = T0
    res = C.run(tmp_path, started=started, is_schedule=True,
                prev_closings=[], prev_runs=[], fetched=(mu, mk, {"matchups_http": 200, "markets_http": 200}))
    assert res["ok"] and res["n"] == 1 and res["n_closing"] == 1
    latest = json.loads((tmp_path / "latest.json").read_text())
    clos = json.loads((tmp_path / "closings.json").read_text())
    st = json.loads((tmp_path / "status.json").read_text())
    pu = json.loads((tmp_path / "punctuality.json").read_text())
    assert latest["events"][0]["h"] == "Home"
    assert clos["events"][0]["window"] == "0-15"
    assert st["ok"] is True and st["delay_sec"] is not None
    # started T0 = 16:00, слот 15:48, delay 12 мин
    assert pu["runs"][0]["delay_sec"] == 12 * 60
    assert (tmp_path / "index.html").exists()


def test_btts_parses_yes_no_and_ignores_first_half():
    start = C.iso(T0 + timedelta(hours=2))
    mu = [
        _mu(1, "Home", "Away", start, "England - Premier League"),
        _mu(2, "Only", "Half", start),
        _mu(3, "Wrong", "Period", start),
        _mu(4, "Other", "Desc", start),
        _mu(5, "Closed", "Line", start),
        _mu(6, "One", "Side", start),
        _btts_special(101, 1, 1001, 1002),
        _btts_special(102, 1, 1003, 1004, desc="Both Teams To Score? 1st Half", period=1),
        _btts_special(201, 2, 2001, 2002, desc="Both Teams To Score? 1st Half", period=1),
        _btts_special(301, 3, 3001, 3002, period=0),
        _btts_special(401, 4, 4001, 4002, desc="Both Teams To Score and Total Goals", period=0),
        _btts_special(501, 5, 5001, 5002),
        _btts_special(601, 6, 6001, 6002),
    ]
    ml1 = _ml(1, 2.1, 3.4, 3.5)
    ml1["limits"] = [{"amount": 500, "type": "maxRiskStake"}]
    mk = [
        ml1,
        _ah(1, -0.5, 1.95, 1.95),
        _tot(1, 2.5, 1.90, 2.00),
        _ml(2, 1.8, 3.6, 4.2),
        _ml(3, 1.7, 3.7, 4.4),
        _ml(4, 2.4, 3.2, 2.9),
        _ml(5, 2.2, 3.3, 3.1),
        _ml(6, 2.0, 3.4, 3.6),
        # американские Yes/No, No в списке цен первый; status у прямого спешала нет
        _btts_market(101, 1001, 1002, -146, 116, period=0),
        _btts_market(102, 1003, 1004, 1.50, 2.50, period=1),
        _btts_market(201, 2001, 2002, 1.50, 2.50, period=1),
        # то же описание полного матча, но цена 1-го тайма / другого периода
        _btts_market(301, 3001, 3002, 1.20, 3.20, period=1),
        _btts_market(401, 4001, 4002, 1.40, 2.80, period=0),
        _btts_market(501, 5001, 5002, -110, -110, period=0, status="closed"),
        {"matchupId": 601, "type": "moneyline", "period": 0, "key": "s;0;m",
         "prices": [{"participantId": 6001, "price": -120}]},
    ]
    snap = C.parse_snapshot(mu, mk, T0)
    by_id = {e["id"]: e for e in snap["events"]}
    assert set(by_id) == {1, 2, 3, 4, 5, 6}
    ev = by_id[1]
    assert ev["btts"] == [round(1 + 100 / 146, 3), round(1 + 116 / 100, 3)]
    assert ev["btts"] == [1.685, 2.16]
    assert ev["x12"] == [2.1, 3.4, 3.5]
    assert ev["ah"] == [[-0.5, 1.95, 1.95]]
    assert ev["tot"] == [[2.5, 1.9, 2.0]]
    assert ev["lim"] == 500
    assert ev["h"] == "Home" and ev["a"] == "Away"
    for pid in (2, 3, 4, 5, 6):
        assert "btts" not in by_id[pid]
        assert "x12" in by_id[pid]


def test_closing_btts_only_from_real_snapshot():
    start = C.iso(T0)
    with_b = {"id": 7, "lg": "L", "h": "A", "a": "B", "start": start,
              "x12": [2.0, 3.4, 3.8], "btts": [1.8, 2.0]}
    without = {"id": 7, "lg": "L", "h": "A", "a": "B", "start": start,
               "x12": [2.1, 3.2, 3.9]}
    far = C.closing_candidate(with_b, T0 - timedelta(minutes=20))
    near_without = C.closing_candidate(without, T0 - timedelta(minutes=5))
    assert far["btts"] == [1.8, 2.0]
    assert "btts" not in near_without
    # более близкий снимок без цены не тащит старую пару
    kept = C.better_closing(near_without, far)
    assert kept is near_without and "btts" not in kept
    near = C.closing_candidate({**with_b, "btts": [1.7, 2.1]}, T0 - timedelta(minutes=5))
    kept2 = C.better_closing(near, far)
    assert kept2["btts"] == [1.7, 2.1]
    assert kept2["x12"] == [2.0, 3.4, 3.8]
