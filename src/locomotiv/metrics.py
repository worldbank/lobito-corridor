"""Metric layer: reads metrics/metrics.yaml and answers  metric x group-by x filters  questions.

    q = MetricEngine.from_dir(config.OUT_DIR)
    q.query(["total_funding_usd", "mapped_activities"], by=["country"], filters={"sector": ["Energy"], "province": ["Benguela"]})

Engine: DuckDB if installed (recommended on your laptop), otherwise stdlib SQLite - same SQL, same results.
Only whitelisted dimension names reach the SQL text; filter VALUES are always bound parameters.
"""
from __future__ import annotations
import sqlite3
from pathlib import Path
import pandas as pd
import yaml
from .config import METRICS_SPEC as DEFAULT_SPEC
DATE_COLS = ["start_date", "end_date", "submitted_at"]


def load_spec(path: Path = DEFAULT_SPEC) -> dict:
    return yaml.safe_load(open(path, encoding="utf-8"))


class MetricEngine:
    def __init__(self, tables: dict[str, pd.DataFrame], spec: dict | None = None):
        self.spec = spec or load_spec()
        self.dims, self.metrics = self.spec["dimensions"], self.spec["metrics"]
        self.bridges = self.spec["tables"]["bridges"]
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
    def from_dir(cls, directory: str | Path, spec=None):
        d = Path(directory)
        s = spec or load_spec()
        names = [s["tables"]["activity"]] + [b["table"] for b in s["tables"]["bridges"].values()]
        return cls({n: pd.read_csv(d / f"{n}.csv", dtype={"activity_id": str}, encoding="utf-8-sig") for n in names}, s)

    def _register(self, name: str, df: pd.DataFrame):
        df = df.copy()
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

    def build_sql(self, metrics, by=(), filters=None, start_from=None, start_to=None):
        for m in metrics:
            if m not in self.metrics:
                raise KeyError(f"Unknown metric '{m}'")
        select, group, joins, where, params = [], [], [], [], []
        for i, d in enumerate(by):
            if d in self.dims:
                col = f'a.{self.dims[d]["column"]}'
            elif d in self.bridges:
                b = self.bridges[d]; alias = f"g{i}"
                joins.append(f'JOIN {b["table"]} {alias} ON {alias}.activity_id = a.activity_id')
                col = f'{alias}.{b["column"]}'
            else:
                raise KeyError(f"Unknown dimension '{d}'")
            select.append(f'{col} AS "{d}"'); group.append(col)
        for m in metrics:
            select.append(f'{self.metrics[m]["sql"]} AS "{m}"')
        for d, vals in (filters or {}).items():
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
        sql = f'SELECT {", ".join(select)} FROM dim_activity a ' + " ".join(joins)
        if where:
            sql += " WHERE " + " AND ".join(where)
        if group:
            # explicit NULLS LAST: DuckDB defaults to NULLS LAST, SQLite to NULLS FIRST
            sql += " GROUP BY " + ", ".join(group) + " ORDER BY " + ", ".join(f"{g} NULLS LAST" for g in group)
        return sql, params

    def query(self, metrics, by=(), filters=None, start_from=None, start_to=None) -> pd.DataFrame:
        sql, params = self.build_sql(list(metrics), list(by), filters, start_from, start_to)
        cur = self._con.execute(sql, params)
        rows = cur.fetchall()
        cols = [d[0] for d in cur.description]
        return pd.DataFrame(rows, columns=cols)
