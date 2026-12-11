"""Measure how well AI triage matches hand-labeled tickets.

Usage (needs LLM_PROVIDER, LLM_MODEL and LLM_API_KEY in .env):
    python -m eval.run_eval
"""

import json
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from triage import classify_ticket

DATA = Path(__file__).resolve().parent / "tickets.jsonl"
REPORT = Path(__file__).resolve().parent / "results.md"


def main():
    tickets = [json.loads(line) for line in DATA.read_text().splitlines() if line]
    rows = []
    category_hits = priority_hits = failures = 0

    for number, ticket in enumerate(tickets, start=1):
        result = classify_ticket(ticket["title"], ticket["description"])

        if result is None:
            failures += 1
            rows.append((number, ticket, None))
            print(f"{number:2}. FAILED  {ticket['title']}")
            continue

        category_ok = result.category == ticket["category"]
        priority_ok = result.suggested_priority == ticket["priority"]
        category_hits += category_ok
        priority_hits += priority_ok
        rows.append((number, ticket, result))
        mark = "ok " if category_ok and priority_ok else "MISS"
        print(f"{number:2}. {mark}  {ticket['title']}")

    total = len(tickets)
    lines = [
        "# AI triage evaluation",
        "",
        f"Tickets: {total} · Failed calls: {failures}",
        f"Category accuracy: {category_hits}/{total} ({category_hits / total:.0%})",
        f"Priority accuracy: {priority_hits}/{total} ({priority_hits / total:.0%})",
        "",
        "## Mismatches",
        "",
        "| # | Ticket | Expected | Got |",
        "| --- | --- | --- | --- |",
    ]

    for number, ticket, result in rows:
        expected = f"{ticket['category']} / {ticket['priority']}"
        if result is None:
            lines.append(f"| {number} | {ticket['title']} | {expected} | failed |")
        elif (result.category, result.suggested_priority) != (
            ticket["category"],
            ticket["priority"],
        ):
            got = f"{result.category} / {result.suggested_priority}"
            lines.append(f"| {number} | {ticket['title']} | {expected} | {got} |")

    REPORT.write_text("\n".join(lines) + "\n")
    print("\n" + "\n".join(lines[2:5]))
    print(f"Report written to {REPORT}")


if __name__ == "__main__":
    main()
