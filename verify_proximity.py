#!/usr/bin/env python3
"""Verify the Dec 2, 2026 batch-4 change: fixture-proximity anchoring.

Each case runs exactly 2 times; both runs are printed verbatim - no
cherry-picking. The pipeline mirrors the production gateway
grounded_search: fetch_results -> prepare_evidence ->
supplement_dated_records -> answer_from_evidence, using the
production modules and endpoints. The fetch passed to the supplement
is wrapped so its firing, its query, and the merged hit set are
visible per run.
"""
import json
import sys

sys.path.insert(0, "/root/myserver")
from sms_search import route_search, fetch_results
from sms_evidence import (prepare_evidence, answer_from_evidence,
                          supplement_dated_records, _target_dates)

cfg = json.load(open("/root/myserver/phone-config.json"))
SEARCH_URL = cfg["sms_web_search_url"]
MODEL_URL = cfg.get("sms_model_url") or "http://127.0.0.1:12340/v1/chat/completions"
MODEL = cfg.get("sms_text_model") or "llama-3.2-3b-instruct-abliterated"
print("search:", SEARCH_URL, "| model:", MODEL, "at", MODEL_URL)

CHIEFS_Q = "Who's playing football American football this Thursday night?"
CHIEFS_HISTORY = [
    {"role": "user", "content": CHIEFS_Q},
    {"role": "assistant", "content": "The Kansas City Chiefs"},
]
SLATE_NAMES = ["Columbus Crew", "FC Cincinnati", "Charlotte",
               "FC Dallas", "Vancouver"]


def pipeline(label, query, question=None, history=()):
    print("\n" + "=" * 70)
    print(label)
    print("QUERY:", query)
    targets = _target_dates(query)
    if targets:
        print("TARGET DATES:", sorted(targets))
    hits = fetch_results(query, SEARCH_URL)
    print("HITS:", [h["url"] for h in hits])
    records = prepare_evidence(hits, query)
    supp_calls = []

    def tracking_fetch(q):
        got = fetch_results(q, SEARCH_URL)
        supp_calls.append((q, [h["url"] for h in got]))
        return got

    records = supplement_dated_records(query, hits, records, tracking_fetch)
    print("SUPPLEMENT FIRED:", bool(supp_calls))
    for q, urls in supp_calls:
        print("SUPPLEMENT QUERY:", q)
        print("SUPPLEMENT HITS:", urls)
    merged = {h["url"] for h in hits} | {u for _, us in supp_calls for u in us}
    print("MLSSCHEDULE IN MERGED HITS:",
          [u for u in sorted(merged) if "mlsschedule" in u] or "no")
    print("RECORDS KEPT:", len(records))
    for i, r in enumerate(records, 1):
        print(f"--- record {i} [{r['retrieval']}] anchored={r.get('anchored')} {r['url']}")
    answer, links, verified = answer_from_evidence(
        MODEL_URL, MODEL, question or query, records, history)
    print("VERIFIED:", verified)
    print("ANSWER:", answer)
    return answer, verified


def check(label, ok):
    print(f">>> {label}: {'PASS' if ok else 'FAIL'}")
    return ok


def twice(label, *args, **kwargs):
    return [pipeline(f"{label} — RUN {run}", *args, **kwargs) for run in (1, 2)]


# (a) MLS weekend - verified AND >=2 fixtures from the Dec 4-6 slate
for run, (answer, verified) in enumerate(
        twice("(a) MLS weekend", "Any MLS Games coming up this weekend?"), 1):
    named = [n for n in SLATE_NAMES if n.lower() in answer.lower()]
    check(f"(a) run {run} (fixtures named: {named})",
          bool(verified) and len(named) >= 2)

# (b) Thursday night football - verified AND both teams named
for run, (answer, verified) in enumerate(twice("(b) Thursday night football", CHIEFS_Q), 1):
    low = answer.lower()
    check(f"(b) run {run}",
          bool(verified) and "chiefs" in low and "rams" in low)

# (c) Follow-up: contextual route, then pipeline with Chiefs history
print("\n" + "=" * 70)
print("(c) route for the follow-up")
route = route_search("Who are they playing against?", [CHIEFS_Q])
print("ROUTE:", route)
if route and route[0]:
    for run, (answer, verified) in enumerate(twice(
            "(c) follow-up pipeline", route[0],
            question="Who are they playing against?",
            history=CHIEFS_HISTORY), 1):
        check(f"(c) run {run}", bool(verified) and "rams" in answer.lower())
else:
    check("(c) route", False)

# (d) Messi - regression guard
for run, (answer, verified) in enumerate(
        twice("(d) Messi", "Interesting - what team is Lionel Messi on?"), 1):
    check(f"(d) run {run}", bool(verified) and "inter miami" in answer.lower())

# (e) Chiefs record - regression guard
for run, (answer, verified) in enumerate(twice(
        "(e) Chiefs record", "What is the Chief's football record?",
        history=CHIEFS_HISTORY), 1):
    check(f"(e) run {run}", bool(verified) and "8-3" in answer)

# (f) Moon gray - non-schedule regression guard
for run, (answer, verified) in enumerate(
        twice("(f) Moon gray", "Why is the moon gray?"), 1):
    check(f"(f) run {run}", bool(verified))

print("\nVERIFY DONE")
