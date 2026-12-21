"""Get raw KoBo submissions into a DataFrame with the SAME schema as the manual CSV download.

Why the export endpoint and not /data/?
  The /data/ API returns XML variable names (e.g. 'group_ab/country') and
  select_multiple answers as one space-separated string. The dashboard logic was built on the
  *labelled CSV export* (readable headers, one 0/1 column per choice). Asking KoBo to generate that
  same export through the API means the downstream code does not change between the manual and the
  automated path. The /data/ endpoint is still used to reconcile submission IDs.

NOTE: written against the KoBo API v2 documentation from memory and NOT run against a live server
(no network in the authoring environment). Test `kobo_export_csv` first on your machine.
"""
from __future__ import annotations
import io, os, time
from datetime import datetime
from pathlib import Path
import pandas as pd
import requests

from .config import CSV_SEP, RAW_DIR


def load_manual_csv(path: str | Path) -> pd.DataFrame:
    return pd.read_csv(path, sep=CSV_SEP, dtype=str, keep_default_na=True)


def _session(token: str) -> requests.Session:
    s = requests.Session()
    s.headers.update({"Authorization": f"Token {token}"})
    return s


def kobo_export_csv(base_url: str, asset_uid: str, token: str,
                    poll_seconds: int = 3, timeout: int = 300) -> pd.DataFrame:
    """Create a CSV export on the server, wait until complete, download and parse it."""
    base = base_url.rstrip("/")
    s = _session(token)
    payload = {
        "type": "csv",
        "lang": "_default",            # labels, as in the manual download
        "hierarchy_in_labels": False,
        "group_sep": "/",
        "multiple_select": "both",     # summary column + one 0/1 column per choice
        "fields_from_all_versions": True,
        "include_media_url": False,
    }
    r = s.post(f"{base}/api/v2/assets/{asset_uid}/exports/", json=payload, timeout=60)
    r.raise_for_status()
    export_url = r.json()["url"]

    t0 = time.time()
    while True:
        info = s.get(export_url, timeout=60)
        info.raise_for_status()
        info = info.json()
        if info.get("status") == "complete":
            break
        if info.get("status") in ("error", "failed"):
            raise RuntimeError(f"KoBo export failed: {info}")
        if time.time() - t0 > timeout:
            raise TimeoutError("KoBo export did not finish in time")
        time.sleep(poll_seconds)

    file_resp = s.get(info["result"], timeout=120)
    file_resp.raise_for_status()
    # utf-8-sig: strips a leading BOM if KoBo adds one, otherwise identical to utf-8
    return pd.read_csv(io.BytesIO(file_resp.content), sep=CSV_SEP, dtype=str, encoding="utf-8-sig")


def kobo_submission_ids(base_url: str, asset_uid: str, token: str, limit: int = 1000) -> pd.DataFrame:
    """_id/_uuid from the /data/ endpoint (paged) - used to reconcile with the export."""
    url = f"{base_url.rstrip('/')}/api/v2/assets/{asset_uid}/data/"
    params = {"limit": limit, "fields": '["_id","_uuid","_submission_time","_validation_status"]'}
    rows = []
    with _session(token) as s:
        while url:
            r = s.get(url, params=params, timeout=60)
            r.raise_for_status()
            page = r.json()
            rows += page.get("results", [])
            url, params = page.get("next"), None
    return pd.json_normalize(rows)


def archive_raw(df: pd.DataFrame, directory: Path = RAW_DIR) -> Path:
    """Keep every download (bronze layer) so any dashboard number can be traced back."""
    directory.mkdir(parents=True, exist_ok=True)
    p = directory / f"kobo_export_{datetime.now():%Y-%m-%d-%H-%M-%S}.csv"
    df.to_csv(p, sep=CSV_SEP, index=False)
    return p


def settings_from_env() -> tuple[str, str, str]:
    from dotenv import load_dotenv
    load_dotenv()
    vals = [os.getenv(k, "") for k in ("KOBO_BASE_URL", "KOBO_ASSET_UID", "KOBO_TOKEN")]
    if not all(vals):
        raise ValueError("Set KOBO_BASE_URL, KOBO_ASSET_UID and KOBO_TOKEN (.env or environment).")
    return vals[0], vals[1], vals[2]
