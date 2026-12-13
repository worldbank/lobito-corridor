from __future__ import annotations
from pathlib import Path
import pandas as pd


def write_tables(tables: dict[str, pd.DataFrame], out_dir: Path, fmt: str = "csv") -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, df in tables.items():
        if fmt == "parquet":
            df.to_parquet(out_dir / f"{name}.parquet", index=False)
        else:  # utf-8 with BOM so Excel / Power BI show accents (Bié, Huíla, Maï Ndombe) correctly
            df.to_csv(out_dir / f"{name}.csv", index=False, encoding="utf-8-sig")


def write_review_workbook(tables: dict[str, pd.DataFrame], path: Path) -> None:
    with pd.ExcelWriter(path, engine="openpyxl") as xl:
        for name, df in tables.items():
            df.to_excel(xl, sheet_name=name[:31], index=False)


def write_delta(spark, tables: dict[str, pd.DataFrame], catalog: str, schema: str) -> None:
    """Databricks only. Overwrites each table (full refresh - the dataset is ~100 rows)."""
    for name, df in tables.items():
        sdf = spark.createDataFrame(df.astype(object).where(df.notna(), None))
        (sdf.write.format("delta").mode("overwrite").option("overwriteSchema", "true")
            .saveAsTable(f"{catalog}.{schema}.{name}"))
