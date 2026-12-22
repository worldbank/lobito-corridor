"""Question bank (questions/questions.yaml): schema, cross-references to metrics.yaml, and every ready question
answered from the public bundle. The bank holds no numbers, so these tests check wiring and wording, and that
answers equal direct MetricEngine queries (never a second calculation)."""
import copy

import pytest
import yaml

from locomotiv import config as cfg
from locomotiv.metrics import MetricEngine
from locomotiv.questions import STATUSES, answer, by_id, load_bank, questions, validate

pytestmark = pytest.mark.skipif(not (cfg.PUBLIC_DIR / "dim_activity.csv").exists(),
                                reason="data/public not built (scripts/build_public_bundle.py)")

BANK = load_bank()
SPEC = yaml.safe_load(open(cfg.METRICS_SPEC, encoding="utf-8"))
Q = MetricEngine.from_dir(cfg.PUBLIC_DIR) if (cfg.PUBLIC_DIR / "dim_activity.csv").exists() else None
READY = [q["id"] for q in questions(BANK, "ready")]


def test_bank_is_valid():
    assert validate(BANK, SPEC) == []
    assert len(BANK["questions"]) >= 30
    assert {q["status"] for q in BANK["questions"]} <= set(STATUSES)


def test_every_theme_has_a_question():
    used = {q["theme"] for q in BANK["questions"]}
    assert set(BANK["themes"]) == used


@pytest.mark.parametrize("qid", READY)
def test_ready_question_answers(qid):
    a = answer(Q, BANK, qid)
    assert a.headline and "{" not in a.headline and "}" not in a.headline
    assert len(a.data) > 0
    assert all(label for _, label, _ in a.definitions)


def test_non_ready_questions_refuse_to_answer():
    for q in BANK["questions"]:
        if q["status"] != "ready":
            with pytest.raises(ValueError):
                answer(Q, BANK, q["id"])


def test_answer_equals_direct_query():
    a = answer(Q, BANK, "q_total_funding")
    r = Q.query(["mapped_activities", "total_funding_usd", "corridor_funding_usd"]).iloc[0]
    assert a.data.iloc[0].total_funding_usd == r.total_funding_usd
    by_country = answer(Q, BANK, "q_funding_by_country").data
    assert by_country.total_funding_usd.sum() == pytest.approx(r.total_funding_usd)


def test_slots_and_param_substitution():
    small = answer(Q, BANK, "q_people_in_zone", slots={"radius_km": 50}).data.iloc[0].population_in_zone
    large = answer(Q, BANK, "q_people_in_zone", slots={"radius_km": 100}).data.iloc[0].population_in_zone
    assert 0 < small < large
    with pytest.raises(ValueError):
        answer(Q, BANK, "q_people_in_zone", slots={"radius_km": 33})        # not in choices
    y = answer(Q, BANK, "q_starting_in_year", slots={"year": 2026})
    assert y.filters == {"start_year": [2026]}
    direct = Q.query(["mapped_activities"], filters={"start_year": [2026]}).iloc[0, 0]
    assert y.data.iloc[0].mapped_activities == direct


def test_user_filter_modes():
    base = answer(Q, BANK, "q_people_in_zone").data.iloc[0].population_in_zone
    # places mode: an activity filter (sector) is ignored, a place filter applies
    same = answer(Q, BANK, "q_people_in_zone", filters={"sector": ["Energy"]}).data.iloc[0].population_in_zone
    assert same == base
    zmb = answer(Q, BANK, "q_people_in_zone", filters={"country": ["Zambia"]}).data.iloc[0].population_in_zone
    assert 0 < zmb < base
    # none mode: every user filter is ignored
    a = answer(Q, BANK, "q_awaiting_validation", filters={"country": ["Zambia"]})
    assert a.filters == {}


def test_compare_runs_once_per_entry():
    a = answer(Q, BANK, "q_existing_vs_full_network")
    assert list(a.data.comparison) == ["Full corridor incl. proposed Zambia link", "Existing railway only"]
    assert a.data.corridor_funding_within_radius_usd.iloc[0] >= a.data.corridor_funding_within_radius_usd.iloc[1]


def test_district_answers_carry_names():
    d = answer(Q, BANK, "q_top_districts").data
    assert {"adm2_name", "adm1_name", "country_label"} <= set(d.columns)
    assert d.adm2_name.notna().all()
    assert list(d.allocated_funding_usd) == sorted(d.allocated_funding_usd, reverse=True)


def test_gap_ranking_drops_unrated_and_carries_names():
    d = answer(Q, BANK, "q_gap_ranking").data
    assert d.gap_ratio.notna().all()
    assert {"adm2_name", "adm1_name", "country_label"} <= set(d.columns)
    assert list(d.funding_shortfall_usd) == sorted(d.funding_shortfall_usd, reverse=True)


def _broken(**changes):
    bank = copy.deepcopy(BANK)
    q = by_id(bank)["q_total_funding"]
    for k, v in changes.items():
        if k.startswith("answer."):
            q["answer"][k.split(".", 1)[1]] = v
        else:
            q[k] = v
    return validate(bank, SPEC)


@pytest.mark.parametrize("changes, expected", [
    ({"answer.metrics": ["no_such_metric"]}, "unknown metrics"),
    ({"answer.metrics": ["total_funding_usd", "population_within_radius"]}, "mixed grain"),
    ({"answer.template": "{nope}"}, "placeholder"),
    ({"answer.view": "pie"}, "view"),
    ({"answer.by": ["colour"]}, "unknown group-by"),
    ({"answer.params": {"radius_km": 50}}, "not declared"),
    ({"theme": "astrology"}, "unknown theme"),
    ({"related": ["q_missing"]}, "related id"),
    ({"caveats": ["not_a_key"]}, "unknown caveat key"),
    ({"status": "needs_metric"}, "only ready questions"),
])
def test_validator_catches(changes, expected):
    errs = _broken(**changes)
    assert any(expected in e for e in errs), errs
