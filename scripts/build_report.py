"""Assemble report/REPORT.md from report/REPORT.src.md by replacing
{{name}} placeholders with the generated tables in report/results/<name>.md
and report/answers.md.

    python scripts/report_tables.py && python scripts/build_report.py
"""
from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from harness.procs import ROOT  # noqa: E402


def main():
    src = open(os.path.join(ROOT, "report", "REPORT.src.md"), encoding="utf-8").read()

    def sub(m):
        name = m.group(1)
        published_tables = {
            "part1_tables": "reproduced/part1_tables.md",
            "part2_tables": "reproduced/part2_tables.md",
            "real_llm_tables": "reproduced/real_llm_tables.md",
            "part3_controlled_tables": "part3_controlled/part3_tables.md",
        }
        if name in published_tables:
            path = os.path.join(ROOT, "report", "results", published_tables[name])
            with open(path, encoding="utf-8") as f:
                return f.read().strip()
        for p in (os.path.join(ROOT, "report", "results", f"{name}.md"), os.path.join(ROOT, "report", f"{name}.md")):
            if os.path.exists(p):
                return open(p, encoding="utf-8").read().strip()
        raise FileNotFoundError(f"Missing report section: {name}")

    out = src
    for _ in range(3):  # sections may contain placeholders themselves
        out = re.sub(r"\{\{(\w+)\}\}", sub, out)
    with open(os.path.join(ROOT, "report", "REPORT.md"), "w", encoding="utf-8") as f:
        f.write(out)
    print("report/REPORT.md written")


if __name__ == "__main__":
    main()
