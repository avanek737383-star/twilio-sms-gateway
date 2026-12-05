#!/usr/bin/env python3
"""Verify the Dec 2, 2026 context/evidence fixes on the production pipeline.

Uses the patched modules exactly as the gateway does:
route_search -> fetch_results -> prepare_evidence -> answer_from_evidence.
Prints each case's route/answer verbatim, failures included.
"""
import json
import sys

sys.path.insert(0, "/root/myserver")
from sms_search import route_search, fetch_results
from sms_evidence import prepare_evidence, answer_from_evidence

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
    hits = fetch_results(query, SEARCH_URL)
    print("HITS:", [h["url"] for h in hits])
    records = prepare_evidence(hits, query)
    for i, r in enumerate(records, 1):
        print(f"--- record {i} [{r['retrieval']}] {r['url']}")
    answer, links, verified = answer_from_evidence(
        MODEL_URL, MODEL, question or query, records, history)
    print("VERIFIED:", verified)
    print("ANSWER:", answer)
    return answer, verified


# (a) Referential follow-up must route contextually and answer with the topic.
print("\n" + "=" * 70)
print("CASE (a) route for the follow-up")
route = route_search("Who are they playing against?", [CHIEFS_Q])
print("ROUTE:", route)
if route and route[0]:
    pipeline("CASE (a) full pipeline on the contextual query", route[0],
             question="Who are they playing against?", history=CHIEFS_HISTORY)

# (b) Messi
pipeline("CASE (b) Messi", "Interesting - what team is Lionel Messi on?")

# (c) MLS weekend
pipeline("CASE (c) MLS weekend", "Any MLS Games coming up this weekend?")

# (d) Thursday night football - both teams
pipeline("CASE (d) Thursday night football", CHIEFS_Q)

# (e) Chiefs record
pipeline("CASE (e) Chiefs record", "What is the Chief's football record?",
         history=CHIEFS_HISTORY)

# (f) Route regressions
print("\n" + "=" * 70)
print("CASE (f) route regressions")
print("chair:", route_search("Interesting. So why is my chair comfortable?",
                             ["Why is the moon gray?"]))
print("moon:", route_search("Why is the moon gray?", []))
print("mls-with-topic:", route_search("Any MLS Games coming up this weekend?",
                                      [CHIEFS_Q]))
print("record-with-topic:", route_search("What is the Chief's football record?",
                                         [CHIEFS_Q]))
