#!/usr/bin/env python3
"""
Unit tests for the Phase 2.5 TypeSafe qualification decision logic.

Pure stdlib — no polars/duckdb/SDK/API needed. Run with any python3:

    python3 tests/test_typesafe_decide.py
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "py_pipeline"))
import phase2_typesafe as t  # noqa: E402

PASSED = 0
FAILED = []


def check(name, cond):
    global PASSED
    if cond:
        PASSED += 1
    else:
        FAILED.append(name)
        print(f"  FAIL: {name}")


def ans(sig, conf, rel, saas, solo, demand, spam):
    return {
        "signal_type": {"choice": sig, "confidence": conf},
        "business_relevance": {"score": rel},
        "is_software_shapeable": {"noul": saas},
        "solo_founder_fit": {"noul": solo},
        "demand_signal": {"noul": demand},
        "spam_or_promo": {"noul": spam},
    }


def main():
    print("== decide() ==")

    d = t.decide(ans("business_idea", 0.9, 2.8, 0.9, 0.8, 0.9, 0.05))
    check("strong idea qualifies", d["ts_qualified"] and d["ts_idea"] and not d["ts_pain_point"])
    check("strong idea high priority", d["ts_priority"] > 8)

    d = t.decide(ans("pain_point", 0.85, 2.1, 0.7, 0.6, 0.7, 0.1))
    check("pain point with demand qualifies", d["ts_qualified"] and d["ts_pain_point"] and not d["ts_idea"])

    d = t.decide(ans("business_idea", 0.8, 2.0, 0.9, 0.8, 0.2, 0.05))
    check("idea without demand & weak relevance does NOT qualify", not d["ts_qualified"])

    d = t.decide(ans("business_idea", 0.8, 2.6, 0.9, 0.8, 0.1, 0.05))
    check("strong relevance bypasses demand gate", d["ts_qualified"])

    d = t.decide(ans("promo_spam", 0.95, 1.0, 0.5, 0.5, 0.5, 0.9))
    check("promo/spam never qualifies", not d["ts_qualified"] and not d["ts_idea"])

    d = t.decide(ans("pain_point", 0.7, 1.2, 0.6, 0.6, 0.7, 0.1))
    check("vague pain point (relevance < 1.5) does NOT qualify", not d["ts_qualified"])

    d = t.decide(ans("business_idea", 0.30, 2.5, 0.9, 0.9, 0.6, 0.05))
    check("low signal confidence -> ts_low_confidence", d["ts_low_confidence"] and d["ts_qualified"])

    d = t.decide(ans("business_idea", 0.95, 3.0, 0.9, 0.9, 0.9, 0.5))
    check("spam > threshold blocks otherwise-strong idea", not d["ts_qualified"])

    d = t.decide(ans("feature_request", 0.9, 3.0, 0.9, 0.9, 0.9, 0.05))
    check("feature_request is not a business idea", not d["ts_idea"] and not d["ts_pain_point"])

    d = t.decide(ans("business_idea", 0.9, 1.5, 0.9, 0.9, 0.6, 0.05))
    check("relevance exactly at threshold qualifies (>= semantics)", d["ts_qualified"])

    # Missing/None-tolerant: empty answers shouldn't crash
    d = t.decide({"signal_type": None, "business_relevance": None, "is_software_shapeable": None,
                  "solo_founder_fit": None, "demand_signal": None, "spam_or_promo": None})
    check("None answers tolerated -> discussion_meta, not qualified", d["ts_signal_type"] == "discussion_meta" and not d["ts_qualified"])

    print("== answer_of() ==")

    class FakeResp1:  # typed accessors (like the real SDK)
        nouls = {"demand_signal": {"noul": 0.9}}
        choices = {"signal_type": {"choice": "pain_point", "confidence": 0.8}}
        scores = {"business_relevance": {"score": 2.1}}

    class FakeResp2:  # answers map fallback
        answers = {"signal_type": {"choice": "business_idea", "confidence": 0.7}}

    check("answer_of prefers typed accessors", t.answer_of(FakeResp1(), "signal_type")["choice"] == "pain_point")
    check("answer_of falls back to answers map", t.answer_of(FakeResp2(), "signal_type")["choice"] == "business_idea")
    check("answer_of returns None for missing", t.answer_of(FakeResp2(), "demand_signal") is None)

    print("== clean_for_eval() / build_state() ==")
    txt = "> quoted preview\nactual reply text here"
    check("clean_for_eval strips quote lines", t.clean_for_eval(txt) == "actual reply text here")
    st = t.build_state({"subreddit": "marketing", "ups": 12.0,
                        "permalink": "/r/marketing/comments/1abc/some_post_title/t1_x/"}, "hello")
    check("build_state extracts post slug", st["post"] == "some post title")
    check("build_state carries subreddit/ups", st["subreddit"] == "marketing" and st["upvotes"] == 12.0)

    print(f"\n{'=' * 40}\nPASSED: {PASSED}   FAILED: {len(FAILED)}")
    if FAILED:
        print("Failures:", FAILED)
        return 1
    print("All decision-logic tests passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
