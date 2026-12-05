#!/usr/bin/env python3
"""Verify the Dec 2, 2026 date-anchor + third-attempt changes.

Each case runs up to 2 times (model variance is real; both runs are
printed verbatim - no cherry-picking). Uses the production modules and
endpoints exactly as the gateway does.
"""
import json
import sys

sys.path.insert(0, "/root/myserver")
from sms_search import route_search, fetch_results
from sms_evidence import prepare_evidence, answer_from_evidence, _target_dates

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
    print("RECORDS KEPT:", len(records))
    for i, r in enumerate(records, 1):
        anchored = any(t in r["passages"].lower() for t in targets) if targets else None
        print(f"--- record {i} [{r['retrieval']}] anchored={anchored} {r['url']}")
    answer, links, verified = answer_from_evidence(
        MODEL_URL, MODEL, question or query, records, history)
    print("VERIFIED:", verified)
    print("ANSWER:", answer)
    return answer, verified


def twice(label, *args, **kwargs):
    for run in (1, 2):
        answer, verified = pipeline(f"{label} — RUN {run}", *args, **kwargs)
        yield answer, verified


# (a) MLS weekend - must verify AND match the Dec 4-6 slate
for _ in twice("CASE (a) MLS weekend", "Any MLS Games coming up this weekend?"):
    pass

# (b) Thursday night football - both teams
for _ in twice("CASE (b) Thursday night football", CHIEFS_Q):
    pass

# (c) Follow-up: contextual route, then pipeline with Chiefs history
print("\n" + "=" * 70)
print("CASE (c) route for the follow-up")
route = route_search("Who are they playing against?", [CHIEFS_Q])
print("ROUTE:", route)
if route and route[0]:
    for _ in twice("CASE (c) follow-up pipeline", route[0],
                   question="Who are they playing against?",
                   history=CHIEFS_HISTORY):
        pass

# (d) Messi
for _ in twice("CASE (d) Messi", "Interesting - what team is Lionel Messi on?"):
    pass

# (e) Chiefs record
for _ in twice("CASE (e) Chiefs record", "What is the Chief's football record?",
               history=CHIEFS_HISTORY):
    pass
