"""Display formatting shared by the dashboard and its tests (no Streamlit import)."""
from __future__ import annotations
import math


def _missing(x) -> bool:
    return x is None or (isinstance(x, float) and math.isnan(x))


def fmt_usd(x) -> str:
    """$10.20bn / $350.0m / $25.0k / $900 - as on the colleague's dashboard (bn with 2 decimals)."""
    if _missing(x):
        return "–"
    x = float(x)
    for div, unit, nd in ((1e9, "bn", 2), (1e6, "m", 1), (1e3, "k", 1)):
        if abs(x) >= div:
            return f"${x / div:,.{nd}f}{unit}"
    return f"${x:,.0f}"


def fmt_int(x) -> str:
    return "–" if _missing(x) else f"{int(x):,}"


def fmt_value(x, fmt: str | None) -> str:
    """Format a value by its `format` in metrics.yaml / layers.yaml (usd, integer, decimal1, decimal2, percent, date)."""
    if fmt == "usd":
        return fmt_usd(x)
    if fmt == "integer":
        return fmt_int(x)
    if fmt == "decimal1":
        return "–" if _missing(x) else f"{float(x):,.1f}"
    if fmt == "decimal2":
        return "–" if _missing(x) else f"{float(x):,.2f}"
    if fmt == "percent":
        return "–" if _missing(x) else f"{100 * float(x):.1f}%"
    return "–" if _missing(x) else str(x)
