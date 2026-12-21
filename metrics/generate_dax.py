"""Print Power BI measures from metrics.yaml  ->  paste into Tabular Editor / 'New measure'."""
from locomotiv.metrics import load_spec

for key, m in load_spec()["metrics"].items():
    if m.get("note"):
        print(f"// {m['note']}")
    print(f"{m['label']} = {m['dax']}\n")
