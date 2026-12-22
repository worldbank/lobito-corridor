"""Question bank (questions/questions.yaml): load, validate and answer analyst questions with the MetricEngine.

    from locomotiv.questions import load_bank, answer
    bank = load_bank()
    a = answer(engine, bank, "q_people_in_zone", slots={"radius_km": 50}, filters={"country": ["Zambia"]})
    a.headline   # "5,123,456 people live within 50 km of the corridor railway (exact zone total)."
    a.data       # the DataFrame behind it;  a.caveats, a.definitions: text shown under the answer

The bank holds no numbers: every value comes from metrics/metrics.yaml through MetricEngine.query. A future LLM
assistant should only choose (question id, slot values, filters) and then call answer(); it must not compute or
write numbers itself. No Streamlit or geo imports here (the app and the tests import it).
"""
from __future__ import annotations
import copy
import re
from dataclasses import dataclass, field

import pandas as pd
import yaml

from . import config as cfg
from .formatting import fmt_value

STATUSES = ("ready", "needs_metric", "needs_pipeline", "needs_layer", "needs_data")
VIEWS = ("kpi", "bar", "table", "timeline", "map")
USER_FILTERS = ("all", "places", "none")
PLACE_FILTERS = ("country", "province")
_PLACEHOLDER = re.compile(r"\{([A-Za-z_][\w.]*)\}")
_ROW_REF = re.compile(r"(?:top|row(?P<n>[1-9]\d*))\.(?P<col>\w+)")   # {top.col} = {row1.col}
DISTRICT_LABELS = ("adm2_name", "adm1_name", "country_label")          # added when an answer is grouped by district
DISTRICT_KEYS = ("adm2_code", "district")   # district-grain group-by (MetricEngine.DISTRICT_KEY) / activity-grain bridge


# ---- loading and validation ---------------------------------------------------------------------------------
def load_bank(path=None, spec: dict | None = None) -> dict:
    """Read and validate the question bank. `spec` = the metrics.yaml dict (read from config if None)."""
    path = path or cfg.QUESTIONS_SPEC
    with open(path, encoding="utf-8") as f:
        bank = yaml.safe_load(f)
    if spec is None:
        with open(cfg.METRICS_SPEC, encoding="utf-8") as f:
            spec = yaml.safe_load(f)
    errors = validate(bank, spec)
    if errors:
        raise ValueError(f"{path}: " + "; ".join(errors))
    return bank


def _group_names(spec: dict) -> set:
    tables = spec.get("tables", {})
    return set(spec.get("dimensions", {})) | set(tables.get("bridges", {})) | set(spec.get("places", {}))


def _metric_params(spec: dict, metrics: list) -> set:
    return {p for m in metrics for p in (spec["metrics"].get(m, {}).get("params") or {})}


def validate(bank: dict, spec: dict) -> list[str]:
    """Schema and cross-reference checks against metrics.yaml. Returns a list of error strings."""
    errs, ids = [], set()
    themes = bank.get("themes") or {}
    common = bank.get("common_caveats") or {}
    metrics = spec.get("metrics", {})
    groups = _group_names(spec)
    places = set(spec.get("places", {}))
    qs = bank.get("questions") or []
    all_ids = {q.get("id") for q in qs}
    for i, q in enumerate(qs):
        qid = q.get("id", f"#{i}")
        e = lambda msg: errs.append(f"{qid}: {msg}")
        for k in ("id", "theme", "question", "variants", "status"):
            if not q.get(k):
                e(f"missing {k}")
        if not str(qid).startswith("q_"):
            e("id must start with q_")
        if qid in ids:
            e("duplicate id")
        ids.add(qid)
        if q.get("theme") not in themes:
            e(f"unknown theme {q.get('theme')!r}")
        if q.get("status") not in STATUSES:
            e(f"status {q.get('status')!r} not in {STATUSES}")
        if not isinstance(q.get("variants", []), list):
            e("variants must be a list")
        for c in q.get("caveats") or []:
            if " " not in c and c not in common:            # a key must exist; free text has spaces
                e(f"unknown caveat key {c!r}")
        for r in q.get("related") or []:
            if r not in all_ids:
                e(f"related id {r!r} does not exist")
        if q.get("user_filters", "all") not in USER_FILTERS:
            e(f"user_filters must be one of {USER_FILTERS}")
        slots = q.get("slots") or {}
        for name, s in slots.items():
            if "default" not in s or s.get("type") not in ("int", "str"):
                e(f"slot {name!r} needs a default and type int|str")
            if s.get("choices") and s["default"] not in s["choices"]:
                e(f"slot {name!r}: default not in choices")
        if q.get("status") != "ready":
            if "answer" in q:
                e("only ready questions have an answer block")
            if not q.get("needs"):
                e("non-ready questions must say what they need (needs:)")
            continue
        a = q.get("answer") or {}
        ms = a.get("metrics") or []
        if not ms:
            e("ready question without answer.metrics")
            continue
        unknown = [m for m in ms if m not in metrics]
        if unknown:
            e(f"unknown metrics {unknown}")
            continue
        grains = {metrics[m].get("grain", "activity") for m in ms}
        if len(grains) > 1:
            e(f"metrics of mixed grain {grains}")
        by = a.get("by") or []
        district_grain = grains == {"district"}
        bad_by = [b for b in by if b not in groups and not (district_grain and b == "adm2_code")]
        if bad_by:
            e(f"unknown group-by {bad_by}")
        if district_grain and any(b not in places and b != "adm2_code" for b in by):
            e(f"district-grain metrics group by places or adm2_code only ({sorted(places)} + adm2_code)")
        for m in ms:
            for need in metrics[m].get("requires_by") or []:
                if need not in by:
                    e(f"metric {m} requires by: {need}")
        allowed_params = _metric_params(spec, ms)
        param_sets = [a.get("params") or {}] + [c.get("params") or {} for c in a.get("compare") or []]
        for ps in param_sets:
            bad = [k for k in ps if k not in allowed_params]
            if bad:
                e(f"params {bad} not declared by its metrics (allowed: {sorted(allowed_params)})")
        for k in (a.get("filters") or {}):
            if k not in groups:
                e(f"unknown filter dimension {k!r}")
        if a.get("view") not in VIEWS:
            e(f"view {a.get('view')!r} not in {VIEWS}")
        srt = a.get("sort")
        if srt and srt.get("by") not in set(ms) | set(by):
            e(f"sort.by {srt.get('by')!r} is not a metric or group-by of the question")
        cols = set(ms) | set(by) | ({"comparison"} if a.get("compare") else set())
        if set(DISTRICT_KEYS) & set(by):
            cols |= set(DISTRICT_LABELS)
        if a.get("dropna") and not set(a["dropna"]) <= cols:
            e(f"dropna {a['dropna']} must name metrics or group-bys of the answer")
        for ph in _PLACEHOLDER.findall(a.get("template", "")):
            row = _ROW_REF.fullmatch(ph)
            if row:
                if row.group("col") not in cols:
                    e(f"template {{{ph}}}: column not in the answer")
                if not by and not a.get("compare"):
                    e("template uses {top.*} / {rowN.*} but the answer has a single row")
            elif ph not in set(ms) | set(slots) | {"n_rows"}:
                e(f"template placeholder {{{ph}}} is not a metric, slot or n_rows")
        raw = yaml.safe_dump({"f": a.get("filters"), "p": param_sets})
        for ph in _PLACEHOLDER.findall(raw):
            if ph not in slots:
                e(f"filter/param placeholder {{{ph}}} has no slot")
        if not a.get("template"):
            e("ready question without a template")
    return errs


def questions(bank: dict, status: str | None = None, theme: str | None = None) -> list[dict]:
    return [q for q in bank["questions"] if (status is None or q["status"] == status)
            and (theme is None or q["theme"] == theme)]


def by_id(bank: dict) -> dict[str, dict]:
    return {q["id"]: q for q in bank["questions"]}


# ---- answering ----------------------------------------------------------------------------------------------
@dataclass
class Answer:
    id: str
    question: str
    headline: str
    data: pd.DataFrame
    view: str
    caveats: list[str] = field(default_factory=list)
    definitions: list[tuple[str, str, str]] = field(default_factory=list)   # (metric id, label, note)
    slots: dict = field(default_factory=dict)
    filters: dict = field(default_factory=dict)


def _slot_values(q: dict, slots: dict | None) -> dict:
    out = {}
    for name, s in (q.get("slots") or {}).items():
        v = (slots or {}).get(name, s["default"])
        v = int(v) if s["type"] == "int" else str(v)
        if s.get("choices") and v not in s["choices"]:
            raise ValueError(f"{q['id']}: slot {name}={v!r} not in {s['choices']}")
        out[name] = v
    return out


def _fill(obj, values: dict):
    """Replace "{slot}" strings (whole value) by the slot's typed value, recursively."""
    if isinstance(obj, str):
        m = re.fullmatch(r"\{(\w+)\}", obj)
        return values[m.group(1)] if m else obj
    if isinstance(obj, list):
        return [_fill(x, values) for x in obj]
    if isinstance(obj, dict):
        return {k: _fill(v, values) for k, v in obj.items()}
    return obj


def _caveat_texts(bank: dict, q: dict) -> list[str]:
    common = bank.get("common_caveats") or {}
    return [common.get(c, c) for c in q.get("caveats") or []]


def answer(engine, bank: dict, qid: str, slots: dict | None = None, filters: dict | None = None,
           start_from=None, start_to=None) -> Answer:
    """Answer a ready question. `filters` are the user's filters (e.g. the sidebar); the question's
    user_filters decides which of them apply (all | places | none). The question's own filters win."""
    q = by_id(bank).get(qid)
    if q is None:
        raise KeyError(f"unknown question {qid!r}")
    if q["status"] != "ready":
        raise ValueError(f"{qid} is not answerable yet (status {q['status']}): {q.get('needs')}")
    a = q["answer"]
    sv = _slot_values(q, slots)
    mode = q.get("user_filters", "all")
    user = {} if mode == "none" else {k: v for k, v in (filters or {}).items()
                                       if mode == "all" or k in PLACE_FILTERS}
    flt = {**user, **_fill(a.get("filters") or {}, sv)}
    if mode == "places":
        start_from = start_to = None
    runs = a.get("compare") or [{"label": None, "params": a.get("params") or {}}]
    frames = []
    for run in runs:
        df = engine.query(a["metrics"], by=a.get("by") or [], filters=flt or None, start_from=start_from,
                          start_to=start_to, metric_params=_fill(run.get("params") or {}, sv) or None)
        if run.get("label") is not None:
            df.insert(0, "comparison", run["label"])
        frames.append(df)
    data = pd.concat(frames, ignore_index=True)
    if a.get("dropna"):
        data = data.dropna(subset=a["dropna"]).reset_index(drop=True)
    srt = a.get("sort")
    if srt:
        data = data.sort_values(srt["by"], ascending=not srt.get("descending", False), kind="stable",
                                na_position="last").reset_index(drop=True)
    if a.get("top_n"):
        data = data.head(int(a["top_n"]))
    key = next((k for k in DISTRICT_KEYS if k in (a.get("by") or [])), None)
    if key and len(data):
        names = engine.district_labels().rename(columns={"adm2_code": key})
        data = data.merge(names, on=key, how="left")
        data = data[[key, *DISTRICT_LABELS] + [c for c in data.columns if c != key and c not in DISTRICT_LABELS]]
    fmts = {m: engine.metrics[m].get("format") for m in a["metrics"]}

    def render(match):
        name = match.group(1)
        if name == "n_rows":
            return f"{len(data):,}"
        if name in sv:
            return f"{sv[name]:,}" if isinstance(sv[name], int) and name != "year" else str(sv[name])
        row = _ROW_REF.fullmatch(name)
        i, col = (int(row.group("n") or 1) - 1, row.group("col")) if row else (0, name)
        if i >= len(data):
            return "–"
        v = data.iloc[i][col]
        return fmt_value(v, fmts[col]) if col in fmts else str(v)

    headline = "No matching activities." if data.empty else _PLACEHOLDER.sub(render, " ".join(a["template"].split()))
    defs = [(m, engine.metrics[m].get("label", m), engine.metrics[m].get("note", "")) for m in a["metrics"]]
    return Answer(id=qid, question=q["question"], headline=headline, data=data, view=a["view"],
                  caveats=_caveat_texts(bank, q), definitions=defs, slots=sv, filters=flt)
