"""Metric layer: reads metrics/metrics.yaml and answers  metric x group-by x filters  questions.

    q = MetricEngine.from_dir(config.OUT_DIR)
    q.query(["total_funding_usd", "mapped_activities"], by=["country"], filters={"sector": ["Energy"], "province": ["Benguela"]})

Engine: DuckDB if installed (recommended on your laptop), otherwise stdlib SQLite - same SQL, same results.
Only whitelisted dimension names reach the SQL text; filter VALUES are always bound parameters.
Metric parameters (e.g. radius_km) are declared in metrics.yaml with a default, written `:name` in the
metric's SQL, cast to float and bound as parameters too:  q.query([...], metric_params={"radius_km": 50})
Reusable SQL fragments live under `fragments:` in metrics.yaml and are written {{name}} in a metric's SQL.

Grain. Most metrics are activity-grain: one SQL over dim_activity (alias a); every filter restricts activities.
Metrics with `grain: district` are computed over dim_adm2 (alias d), one row per district:
* the place filters (spec `places`: country, province) select districts; group-by is allowed on places and on
  `adm2_code` (one row per district, e.g. for the gap ratio table); no activity dimension;
* every other filter (sector, agency, status, dates, ...) is applied where the metric writes {{activity_filter}}
  (a predicate on alias a, e.g. inside the funding numerator) and nowhere else;
* region totals: a metric may take SUM(SUM(x)) OVER (...) over the grouped rows. Districts outside the region
  carry 0 in the r_* fragments, so OVER () is the region total; OVER (PARTITION BY ...) gives the total per
  country (gap_scope = country). Used by the gap-ratio metrics (metrics.yaml), which must match funding_gap().
Activity-grain and district-grain metrics cannot be mixed in one query() call.

Concurrency (Streamlit): build ONE engine (tables loaded once) and give each session `engine.for_session()`,
which shares the in-memory DuckDB database through its own cursor.
"""
from __future__ import annotations
import copy, re, sqlite3
from pathlib import Path
import pandas as pd
import yaml
import numpy as np
from .config import METRICS_SPEC as DEFAULT_SPEC, MIN_POP_GAP_RATIO
DATE_COLS = ["start_date", "end_date", "submitted_at"]


def load_spec(path: Path = DEFAULT_SPEC) -> dict:
    return yaml.safe_load(open(path, encoding="utf-8"))


ACTIVITY_FILTER = "activity_filter"     # {{activity_filter}}: activity predicate inside district-grain metrics
DISTRICT_KEY = "adm2_code"              # group-by key for district-grain metrics (one row per district)


def funding_gap(districts: pd.DataFrame, scope: str = "region", min_pop: float = MIN_POP_GAP_RATIO) -> pd.DataFrame:
    """Funding gap ratio per district, from MetricEngine.district_table() rows (population, funding).

    gap_ratio_i = (F_i / P_i) / (sum F / sum P) over the comparison area; scope "region" uses all districts in the
    region, scope "country" only the districts of the same country. The totals include unrated districts.
    gap_ratio_raw is set for every district with population; gap_ratio only where population >= min_pop.
    shortfall_usd = P_i * (sum F / sum P) - F_i (positive = receives less than its population share).
    Caveat: funding is an equal split over each activity's districts (adm2.py), so ratios are indicative.
    """
    df = districts.copy()
    keys = ["country"] if scope == "country" else []
    if keys:
        f_tot = df.groupby(keys)["funding"].transform("sum")
        p_tot = df.groupby(keys)["population"].transform("sum")
    else:
        f_tot, p_tot = df["funding"].sum(), df["population"].sum()
    per_person = df["funding"] / df["population"].where(df["population"] > 0)
    df["funding_per_person"] = per_person
    df["gap_ratio_raw"] = per_person / (f_tot / p_tot)
    df["rated"] = df["population"] >= min_pop
    df["gap_ratio"] = df["gap_ratio_raw"].where(df["rated"])
    df["shortfall_usd"] = df["population"] * (f_tot / p_tot) - df["funding"]
    return df


def _read(path: Path) -> pd.DataFrame:
    if path.suffix == ".parquet":
        return pd.read_parquet(path)
    return pd.read_csv(path, dtype={"activity_id": str}, encoding="utf-8-sig")


class MetricEngine:
    def __init__(self, tables: dict[str, pd.DataFrame], spec: dict | None = None):
        self.spec = spec or load_spec()
        self.dims, self.metrics = self.spec["dimensions"], self.spec["metrics"]
        self.bridges = self.spec["tables"]["bridges"]
        self._columns: dict[str, list[str]] = {}      # registered table -> columns (for `requires` checks)
        self._use_duck = False
        try:
            import duckdb  # noqa
            self._con = duckdb.connect(":memory:")
            self._use_duck = True
        except ImportError:
            self._con = sqlite3.connect(":memory:")
        for name, df in tables.items():
            self._register(name, df)

    # ---- loading -------------------------------------------------------------------------
    @classmethod
    def from_dir(cls, directory: str | Path, spec=None, extra_dirs=()):
        """Required tables from `directory` (CSV). Optional tables (spec tables.optional) are loaded when found, as
        CSV or Parquet, in `directory` or then in `extra_dirs` (e.g. data/staging for draft layers)."""
        d = Path(directory)
        s = spec or load_spec()
        names = ([s["tables"]["activity"]] + [b["table"] for b in s["tables"]["bridges"].values()]
                 + list(s["tables"].get("extra", [])))
        names = list(dict.fromkeys(names))
        tables = {n: _read(d / f"{n}.csv") for n in names}
        for n in s["tables"].get("optional", []):
            for folder in [d, *map(Path, extra_dirs)]:
                f = next((folder / f"{n}{ext}" for ext in (".csv", ".parquet") if (folder / f"{n}{ext}").exists()), None)
                if f is not None:
                    tables[n] = _read(f)
                    break
        return cls(tables, s)

    def _register(self, name: str, df: pd.DataFrame):
        self._columns[name] = list(df.columns)
        df = df.copy()
        if "activity_id" in df.columns:          # dim_adm2 has none
            df["activity_id"] = df["activity_id"].astype(str)
        for c in DATE_COLS:                       # ISO text in both engines -> identical comparisons
            if c in df.columns:
                df[c] = pd.to_datetime(df[c], errors="coerce").dt.strftime("%Y-%m-%d")
        if self._use_duck:
            self._con.register("_tmp", df)
            self._con.execute(f'CREATE OR REPLACE TABLE "{name}" AS SELECT * FROM _tmp')
            self._con.unregister("_tmp")
        else:
            df.to_sql(name, self._con, index=False, if_exists="replace")

    def district_labels(self) -> pd.DataFrame:
        """adm2_code -> adm2_name, adm1_name, country_label from dim_adm2. Display only (names for tables that
        are grouped by district); never used inside a metric."""
        cur = self._con.execute("SELECT adm2_code, adm2_name, adm1_name, country_label FROM dim_adm2")
        return pd.DataFrame(cur.fetchall(), columns=[d[0] for d in cur.description])

    def for_session(self) -> "MetricEngine":
        """Same tables, own DuckDB cursor (DuckDB connections are not safe to share between threads).
        The sqlite3 fallback cannot share an in-memory database between connections: it returns self."""
        if not self._use_duck:
            return self
        s = copy.copy(self)
        s._con = self._con.cursor()
        return s

    # ---- querying -------------------------------------------------------------------------
    def distinct(self, dimension: str) -> list:
        """Values for a slicer."""
        table, col = self._where(dimension)
        sql = f"SELECT DISTINCT {col} AS v FROM {table} WHERE {col} IS NOT NULL ORDER BY 1"
        return [r[0] for r in self._con.execute(sql).fetchall()]

    def _where(self, dim: str) -> tuple[str, str]:
        if dim in self.dims:
            return "dim_activity", self.dims[dim]["column"]
        if dim in self.bridges:
            return self.bridges[dim]["table"], self.bridges[dim]["column"]
        raise KeyError(f"Unknown dimension '{dim}'")

    def _resolve_params(self, m: str, metric_params: dict) -> dict:
        """Declared params of metric m -> validated values. A param is either a numeric default (value cast to
        float) or {default: x, choices: [...]} (value must be one of the choices)."""
        spec = self.metrics[m]
        for req in spec.get("requires", []):
            if req["column"] not in self._columns.get(req["table"], []):
                raise ValueError(f"Metric '{m}': {req['message']}")
        vals = {}
        for name, p in spec.get("params", {}).items():
            v = metric_params.get(name, p["default"] if isinstance(p, dict) else p)
            if isinstance(p, dict) and "choices" in p:
                if v not in p["choices"]:
                    raise ValueError(f"Metric '{m}': {name}={v!r} not in {p['choices']}")
                vals[name] = str(v)
            else:
                vals[name] = float(v)
        for chk in spec.get("checks", []):
            if all(vals.get(k) == v for k, v in chk.get("when", {}).items()):
                src = chk["values_from"]
                allowed = {float(r[0]) for r in self._con.execute(
                    f'SELECT DISTINCT {src["column"]} FROM {src["table"]}').fetchall() if r[0] is not None}
                if vals[chk["param"]] not in allowed:
                    raise ValueError(f"Metric '{m}': {chk['message']} (available: {sorted(allowed)})")
        return vals

    def _metric_sql(self, m: str, metric_params: dict, out_params: list, activity_filter=("1=1", [])) -> str:
        """Metric SQL with each declared :param replaced by ? (value appended to out_params in order), and
        {{activity_filter}} replaced by the activity predicate (its values appended at that position)."""
        unknown = set(metric_params) - {k for mm in self.metrics.values() for k in mm.get("params", {})}
        if unknown:
            raise KeyError(f"Unknown metric parameter(s) {sorted(unknown)}")
        vals = self._resolve_params(m, metric_params)
        af_sql, af_params = activity_filter
        def bind(match):
            if match.group(0) == "{{" + ACTIVITY_FILTER + "}}":
                out_params.extend(af_params)
                return f"({af_sql})"
            name = match.group(1)
            if name not in vals:
                return match.group(0)
            out_params.append(vals[name])
            return "?"
        return re.sub(r"\{\{" + ACTIVITY_FILTER + r"\}\}|:([A-Za-z_]\w*)", bind, self._expand(self.metrics[m]["sql"]))

    def _expand(self, sql: str) -> str:
        frags = self.spec.get("fragments", {})
        for _ in range(5):                                      # fragments may use other fragments
            new = re.sub(r"\{\{(\w+)\}\}", lambda mm: mm.group(0) if mm.group(1) == ACTIVITY_FILTER
                         else f"({frags[mm.group(1)]})", sql)
            if new == sql:
                return new
            sql = new
        raise ValueError("fragments nested more than 5 deep")

    def region_districts(self, metric_params: dict | None = None,
                         metric: str = "corridor_funding_within_radius_usd") -> list[str]:
        """adm2_codes inside the region defined by fragments.in_region, with the same parameters (and the same
        validation) as `metric` - so a map highlight always matches that metric."""
        vals = self._resolve_params(metric, metric_params or {})
        params = []
        def bind(mm):
            if mm.group(1) in vals:
                params.append(vals[mm.group(1)]); return "?"
            return mm.group(0)
        pred = re.sub(r":([A-Za-z_]\w*)", bind, self._expand("{{in_region}}"))
        rows = self._con.execute(f"SELECT d.adm2_code FROM dim_adm2 d WHERE {pred} ORDER BY 1", params).fetchall()
        return [r[0] for r in rows]

    def grain(self, m: str) -> str:
        return self.metrics[m].get("grain", "activity")

    def _activity_where(self, filters, start_from, start_to, skip=()) -> tuple[list[str], list]:
        """Filter predicates on alias a (dim_activity) and their values; filters named in `skip` are left out."""
        where, params = [], []
        for d, vals in (filters or {}).items():
            if d in skip:
                continue
            vals = [v for v in (vals if isinstance(vals, (list, tuple, set)) else [vals])]
            if not vals:
                continue
            ph = ",".join("?" * len(vals))
            if d in self.dims:
                where.append(f'a.{self.dims[d]["column"]} IN ({ph})')
            elif d in self.bridges:
                b = self.bridges[d]
                where.append(f'EXISTS (SELECT 1 FROM {b["table"]} f WHERE f.activity_id = a.activity_id AND f.{b["column"]} IN ({ph}))')
            else:
                raise KeyError(f"Unknown filter '{d}'")
            params += list(vals)
        if start_from:
            where.append("a.start_date >= ?"); params.append(str(start_from)[:10])
        if start_to:
            where.append("a.start_date <= ?"); params.append(str(start_to)[:10])
        return where, params

    def _district_sql(self, metrics, by, filters, start_from, start_to, metric_params):
        places = self.spec.get("places", {})
        bad = [d for d in by if d not in places and d != DISTRICT_KEY]
        if bad:
            raise ValueError(
                f"District-level metric(s) {metrics} can be grouped only by place ({sorted(places)}) or by "
                f"{DISTRICT_KEY}, not by {bad}: they total districts (population, roads, funding allocated to "
                f"districts), and an activity dimension does not split districts. Use the activity filters instead, "
                f"or an activity-level metric.")
        for m in metrics:
            need = set(self.metrics[m].get("requires_by", []))
            if not need <= set(by):
                raise ValueError(f"Metric '{m}' must be grouped by {sorted(need)}")
        select, group, where, params, select_params = [], [], [], [], []
        for d in by:
            col = f'd.{DISTRICT_KEY}' if d == DISTRICT_KEY else f'd.{places[d]["column"]}'
            select.append(f'{col} AS "{d}"'); group.append(col)
        for d, vals in (filters or {}).items():
            if d not in places:
                continue
            vals = [v for v in (vals if isinstance(vals, (list, tuple, set)) else [vals])]
            if vals:
                where.append(f'd.{places[d]["column"]} IN ({",".join("?" * len(vals))})'); params += list(vals)
        aw, ap = self._activity_where(filters, start_from, start_to, skip=set(places))
        af = (" AND ".join(aw) if aw else "1=1", ap)
        for m in metrics:
            select.append(f'{self._metric_sql(m, metric_params or {}, select_params, af)} AS "{m}"')
        sql = f'SELECT {", ".join(select)} FROM dim_adm2 d'
        if where:
            sql += " WHERE " + " AND ".join(where)
        if group:
            sql += " GROUP BY " + ", ".join(group) + " ORDER BY " + ", ".join(f"{g} NULLS LAST" for g in group)
        return sql, select_params + params

    def build_sql(self, metrics, by=(), filters=None, start_from=None, start_to=None, metric_params=None):
        for m in metrics:
            if m not in self.metrics:
                raise KeyError(f"Unknown metric '{m}'")
        grains = {self.grain(m) for m in metrics}
        if len(grains) > 1:
            raise ValueError(f"Cannot mix activity-level and district-level metrics in one query: "
                             f"{ {m: self.grain(m) for m in metrics} }. Query them separately.")
        if grains == {"district"}:
            return self._district_sql(metrics, list(by), filters, start_from, start_to, metric_params)
        select, group, joins, where, params, select_params = [], [], [], [], [], []
        for i, d in enumerate(by):
            if d in self.dims:
                col = f'a.{self.dims[d]["column"]}'
            elif d in self.bridges:
                b = self.bridges[d]; alias = b.get("alias", f"g{i}")
                joins.append(f'JOIN {b["table"]} {alias} ON {alias}.activity_id = a.activity_id')
                col = f'{alias}.{b["column"]}'
            else:
                raise KeyError(f"Unknown dimension '{d}'")
            select.append(f'{col} AS "{d}"'); group.append(col)
        for m in metrics:
            need = set(self.metrics[m].get("requires_by", []))
            if not need <= set(by):
                raise ValueError(f"Metric '{m}' must be grouped by {sorted(need)}")
            select.append(f'{self._metric_sql(m, metric_params or {}, select_params)} AS "{m}"')
        where, params = self._activity_where(filters, start_from, start_to)
        sql = f'SELECT {", ".join(select)} FROM dim_activity a ' + " ".join(joins)
        if where:
            sql += " WHERE " + " AND ".join(where)
        if group:
            # explicit NULLS LAST: DuckDB defaults to NULLS LAST, SQLite to NULLS FIRST
            sql += " GROUP BY " + ", ".join(group) + " ORDER BY " + ", ".join(f"{g} NULLS LAST" for g in group)
        return sql, select_params + params   # SELECT placeholders come before WHERE ones in the SQL text

    def query(self, metrics, by=(), filters=None, start_from=None, start_to=None, metric_params=None) -> pd.DataFrame:
        sql, params = self.build_sql(list(metrics), list(by), filters, start_from, start_to, metric_params)
        cur = self._con.execute(sql, params)
        rows = cur.fetchall()
        cols = [d[0] for d in cur.description]
        return pd.DataFrame(rows, columns=cols)

    def district_table(self, filters=None, start_from=None, start_to=None, metric_params=None,
                       metric: str = "funding_in_selected_districts_usd") -> pd.DataFrame:
        """One row per district inside the selected region (rule, radius, network as in `metric`) that passes the
        place filters: population (whole district, d_population) and funding allocated by the activities that pass
        the activity filters (d_funding). Same fragments as the district-grain metrics, so the region and the
        filters cannot drift from them. Used by funding_gap()."""
        vals = self._resolve_params(metric, metric_params or {})
        places = self.spec.get("places", {})
        aw, af_params = self._activity_where(filters, start_from, start_to, skip=set(places))
        af_sql = " AND ".join(aw) if aw else "1=1"
        out_params: list = []
        def bind(text: str) -> str:
            def repl(match):
                if match.group(0) == "{{" + ACTIVITY_FILTER + "}}":
                    out_params.extend(af_params)
                    return f"({af_sql})"
                name = match.group(1)
                if name not in vals:
                    return match.group(0)
                out_params.append(vals[name])
                return "?"
            return re.sub(r"\{\{" + ACTIVITY_FILTER + r"\}\}|:([A-Za-z_]\w*)", repl, self._expand(text))
        select = bind("d.adm2_code AS adm2_code, d.adm2_name AS adm2_name, d.country_label AS country, "
                      "{{d_population}} AS population, {{d_funding}} AS funding")
        region = bind("{{in_region}}")
        where, place_params = [], []
        for dim, v in (filters or {}).items():
            if dim not in places:
                continue
            v = list(v) if isinstance(v, (list, tuple, set)) else [v]
            if v:
                where.append(f'd.{places[dim]["column"]} IN ({",".join("?" * len(v))})')
                place_params += v
        sql = f"SELECT {select} FROM dim_adm2 d WHERE {region}" + "".join(f" AND {w}" for w in where) + " ORDER BY 1"
        cur = self._con.execute(sql, out_params + place_params)
        return pd.DataFrame(cur.fetchall(), columns=[d[0] for d in cur.description])

