import csv
from pathlib import Path

from resilience.attacks import THRESHOLDS

CATEGORIES = ("quality", "platform", "attacker", "adversarial", "collusion", "real", "stegattack")


def write_report(rows: list[dict], out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "resilience.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    lines = ["# Resilience report", ""]
    for cat in CATEGORIES:
        group = [r for r in rows if r["category"] == cat]
        if not group:
            continue
        lines += [f"## {cat}", "", "| test | tier | success | confidence | status |", "|---|---|---|---|---|"]
        for r in group:
            th = THRESHOLDS.get(r["tier"])
            status = "info" if th is None else ("PASS" if r["rate"] >= th else "FAIL")
            lines.append(f"| {r['id']} | {r['tier']} | {r['rate']:.0%} | {r['confidence']:.2f} | {status} |")
        lines.append("")
    (out / "resilience.md").write_text("\n".join(lines), encoding="utf-8")
