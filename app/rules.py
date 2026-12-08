"""Deterministic rules that run after extraction (Solution Design, Section 1).

The LLM never has the last word: type and range checks, taxonomy membership,
source-excerpt verification, cross-field checks and prompt-injection screening all
run here, and any failure lowers confidence and flags the field for a person.
"""
from __future__ import annotations

import re

from .dictionary import FIELD_BY_KEY, FIELDS, STAGES, TAXONOMY_INDUSTRY
from .extract import HEDGE, INJECTION

def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


def flag(code: str, message: str, severity: str = "review"):
    return {"code": code, "message": message, "severity": severity}


def apply_rules(fields: list[dict], redacted: dict[str, str], prior: dict | None):
    """Mutates and returns (fields, record_flags). `prior` = values of the venture's latest approved
    earlier record, or None."""
    record_flags = []
    injected_q = {qid for qid, t in redacted.items() if INJECTION.search(t or "")}
    if injected_q:
        record_flags.append(flag("injection", "Survey text contains instruction-like wording. "
                                 "It was treated as data only; check these answers closely.", "block"))
    all_text = {qid: _norm(t) for qid, t in redacted.items()}
    by_key = {f["key"]: f for f in fields}

    for f in fields:
        spec = FIELD_BY_KEY[f["key"]]
        f["flags"] = []
        val = f["value"]

        if f.get("question_id") in injected_q:
            f["flags"].append(flag("injection", "This answer contains instruction-like text"))
            f["confidence"] = min(f["confidence"], 0.3)

        # type coercion
        if val is not None:
            try:
                if spec["kind"] == "integer":
                    val = int(round(float(val)))
                elif spec["kind"] == "number":
                    val = float(val)
                    val = int(val) if val == int(val) else round(val, 2)
                else:
                    val = str(val).strip()
            except (TypeError, ValueError):
                f["flags"].append(flag("type", f"Value {val!r} is not a valid {spec['kind']}"))
                val, f["confidence"] = None, 0.0
            f["value"] = val

        if val is None:
            f["flags"].append(flag("missing", "Required field not found in the founder's words"))
            f["confidence"] = 0.0
            continue

        # taxonomy
        if spec["kind"] == "categorical" and val not in spec["allowed"]:
            f["flags"].append(flag("taxonomy", f"{val!r} is not in the incubator taxonomy"))
            f["value"], f["confidence"] = ("Other" if f["key"] == "industry" else None), 0.3
        if f["key"] == "industry" and f["value"] == "Other":
            f["flags"].append(flag("other", "'Other' always goes to a person"))

        # range
        if spec["kind"] in ("integer", "number"):
            if val < spec.get("min", float("-inf")) or val > spec.get("max", float("inf")):
                f["flags"].append(flag("range", f"{val:,} is outside {spec['min']:,}–{spec['max']:,}"))
                f["confidence"] = min(f["confidence"], 0.3)

        # every value must be supported by the founder's words
        src = _norm(f.get("source", ""))
        if not src or not any(src in t for t in all_text.values()):
            f["flags"].append(flag("source", "No matching excerpt in the founder's answers"))
            f["confidence"] = min(f["confidence"], 0.3)

        # hopes are not facts
        if spec["financial"] and HEDGE.search(f.get("source", "")):
            f["flags"].append(flag("aspirational", "Source reads as a hope or target, not an achieved figure"))
            f["confidence"] = min(f["confidence"], 0.35)

    # cross-field and over-time checks
    fund, rev, stage = by_key["funding_usd"], by_key["revenue_usd"], by_key["stage"]
    if prior and fund["value"] is not None and prior.get("funding_usd") is not None:
        if fund["value"] < prior["funding_usd"]:
            fund["flags"].append(flag(
                "decreasing", f"Cumulative funding fell from ${prior['funding_usd']:,} last record to ${fund['value']:,}"))
            fund["confidence"] = min(fund["confidence"], 0.4)
    if rev["value"] and stage["value"] == "Idea":
        rev["flags"].append(flag("inconsistent", "Revenue reported but stage is 'Idea'"))
        rev["confidence"] = min(rev["confidence"], 0.5)
    emp, fnd = by_key["employees"], by_key["founders"]
    if emp["value"] is not None and fnd["value"] is not None and emp["value"] > 0 and fnd["value"] > emp["value"] + 3:
        fnd["flags"].append(flag("inconsistent", "More founders than the team size plausibly supports"))
        fnd["confidence"] = min(fnd["confidence"], 0.5)

    for f in fields:
        spec = FIELD_BY_KEY[f["key"]]
        f["financial"] = spec["financial"]
    return fields, record_flags


def is_flagged(f: dict, threshold: float) -> bool:
    return f["confidence"] < threshold or bool(f.get("flags"))
