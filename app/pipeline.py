"""Landen pipeline: ingest -> redact -> extract -> rules -> route -> review -> CRM.

Guardrails from the governance slide, enforced in code:
  * No invented values   - every value needs a verified source excerpt; missing stays null.
  * No direct AI writes  - only records that pass the rules at high confidence (or a person approves)
                           reach the CRM, and every write is logged.
  * No founder ranking   - nothing here scores or compares founders.
"""
from __future__ import annotations

import difflib
import json
import random
import re
from datetime import datetime, timedelta, timezone

from . import db
from .dictionary import FIELD_BY_KEY, FIELDS, PERIOD_ORDER, QUESTION_BY_ID, label_for
from .extract import MockExtractor, get_extractor, redact, unredact, _missing
from .rules import apply_rules, is_flagged

AUDIT_MIN_SAMPLE = 5          # audited records before the 95% rollback rule can fire
AUDIT_TARGET = 0.95
_extractor = None


def extractor():
    global _extractor
    if _extractor is None:
        _extractor = get_extractor()
    return _extractor


def set_extractor(e):
    global _extractor
    _extractor = e


class Conflict(Exception):
    pass


# --------------------------------------------------------------------------- venture resolution

def _norm_name(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def resolve_venture(venture_id, venture_name):
    """One venture ID is issued at acceptance and carried everywhere. If the survey link lost it,
    fall back to fuzzy name matching and ask a person to confirm."""
    flags = []
    if venture_id:
        v = db.one("SELECT * FROM ventures WHERE id=?", (venture_id,))
        if not v:
            raise ValueError(f"Unknown venture ID {venture_id}")
        return v["id"], flags
    name = (venture_name or "").strip()
    if not name:
        raise ValueError("A venture ID or venture name is required")
    best, score = None, 0.0
    for v in db.rows("SELECT * FROM ventures"):
        s = difflib.SequenceMatcher(None, _norm_name(name), _norm_name(v["name"])).ratio()
        if s > score:
            best, score = v, s
    if best and score >= 0.97:
        return best["id"], flags
    if best and score >= 0.6:
        flags.append({"code": "venture_match", "severity": "review",
                      "message": f"No venture ID on the survey. Closest existing venture: {best['name']} "
                                 f"({best['id']}, name match {score:.0%}). Confirm it is the same venture."})
        return best["id"], flags
    n = len(db.rows("SELECT id FROM ventures")) + 1
    vid = f"V-{n:04d}"
    db.run("INSERT INTO ventures(id,name,domain,cohort,created_at) VALUES(?,?,?,?,?)",
           (vid, name, "", "Unassigned", db.now()))
    flags.append({"code": "venture_new", "severity": "review",
                  "message": f"No venture ID and no close name match. Created {vid} for '{name}'. "
                             "Confirm it is not a duplicate."})
    return vid, flags


def prior_values(venture_id, period_order):
    r = db.one("SELECT vals FROM crm_records WHERE venture_id=? AND period_order<? "
               "ORDER BY period_order DESC, id DESC LIMIT 1", (venture_id, period_order))
    return json.loads(r["vals"]) if r else None


# --------------------------------------------------------------------------- core run

def run_extraction(answers, contact_name, contact_email, venture_id, period_order, ext=None):
    """Redact -> extract -> rules. No DB writes. Used by ingest and by the evaluation."""
    ext = ext or extractor()
    redacted, token_map = redact(answers, contact_name, contact_email)
    flags = []
    try:
        fields = ext.extract(redacted)
    except Exception as e:  # vendor outage, bad key, malformed reply: the manual process is the fallback
        fields = [_missing(f["key"], f["question"]) for f in FIELDS]
        flags.append({"code": "extractor_error", "severity": "block",
                      "message": f"Extraction failed ({type(e).__name__}). Enter these values by hand."})
    fields, rule_flags = apply_rules(fields, redacted, prior_values(venture_id, period_order) if venture_id else None)
    for f in fields:  # names were masked for the model only; the CRM is where names live
        if isinstance(f["value"], str):
            f["value"] = unredact(f["value"], token_map)
    return fields, flags + rule_flags, redacted, token_map


def ingest(answers, period, venture_id=None, venture_name=None, contact_name="", contact_email="",
           is_seed=False, gold=None, actor="Survey webhook", submitted_at=None):
    if period not in PERIOD_ORDER:
        raise ValueError(f"Unknown period {period!r}")
    answers = {q: (answers.get(q) or "").strip() for q in QUESTION_BY_ID}
    if not any(answers.values()):
        raise ValueError("The submission has no answers")
    settings = db.get_settings()
    venture_id, link_flags = resolve_venture(venture_id, venture_name)
    order = PERIOD_ORDER[period]
    fields, flags, redacted, token_map = run_extraction(answers, contact_name, contact_email, venture_id, order)
    flags = link_flags + flags
    threshold = settings["threshold"]

    flagged = [f for f in fields if is_flagged(f, threshold)]
    reasons = []
    if flags:
        reasons += [fl["message"] for fl in flags]
    if flagged:
        reasons.append(f"{len(flagged)} field(s) below the {threshold:.0%} confidence bar or failing a rule")
    if settings["mode"] == "full_review":
        reasons.append("Full-review mode is on (audited accuracy fell below 95%)")
    status = "needs_review" if (flags or flagged or settings["mode"] == "full_review") else "auto_approved"

    sid = db.run(
        "INSERT INTO submissions(venture_id,period,period_order,submitted_at,contact_name,contact_email,answers,"
        "redacted,token_map,status,route_reason,record_flags,link_confirmed,extractor,is_seed,gold,created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (venture_id, period, order, submitted_at or db.now(), contact_name, contact_email, json.dumps(answers),
         json.dumps(redacted), json.dumps(token_map), status, " · ".join(reasons), json.dumps(flags),
         0 if any(fl["code"].startswith("venture_") for fl in flags) else 1, extractor().name,
         1 if is_seed else 0, json.dumps(gold) if gold else None, db.now()))
    for f in fields:
        fl = is_flagged(f, threshold)
        db.run("INSERT INTO fields(submission_id,key,value,confidence,source,question_id,note,flags,flagged,state)"
               " VALUES(?,?,?,?,?,?,?,?,?,?)",
               (sid, f["key"], json.dumps(f["value"]), f["confidence"], f.get("source", ""), f.get("question_id", ""),
                f.get("note", ""), json.dumps(f.get("flags", [])), int(fl), "pending" if fl else "ok"))
    db.log(actor, "ingested", sid, f"{venture_id} · {period} · extractor: {extractor().name}")
    db.log("Landen", "routed:" + status, sid, " · ".join(reasons) or "All fields high confidence, all rules passed")
    if status == "auto_approved":
        post_to_crm(sid, "Landen (auto-approved)")
    return sid


def post_to_crm(sid, posted_by):
    sub = db.one("SELECT * FROM submissions WHERE id=?", (sid,))
    vals = {}
    for f in db.rows("SELECT * FROM fields WHERE submission_id=?", (sid,)):
        raw = f["final_value"] if f["final_value"] is not None else f["value"]
        vals[f["key"]] = json.loads(raw)
    db.run("INSERT OR REPLACE INTO crm_records(submission_id,venture_id,period,period_order,vals,posted_by,posted_at)"
           " VALUES(?,?,?,?,?,?,?)", (sid, sub["venture_id"], sub["period"], sub["period_order"], json.dumps(vals),
                                      posted_by, db.now()))
    db.log(posted_by, "posted_to_crm", sid, json.dumps(vals))


# --------------------------------------------------------------------------- serialisation

def _field_out(f, token_map):
    spec = FIELD_BY_KEY[f["key"]]
    conf = f["confidence"]
    return {"key": f["key"], "label": spec["label"], "kind": spec["kind"], "financial": spec["financial"],
            "help": spec["help"], "unit": spec.get("unit"), "allowed": spec.get("allowed"),
            "value": json.loads(f["value"]), "final_value": json.loads(f["final_value"]) if f["final_value"] else None,
            "confidence": conf, "label_conf": label_for(conf), "source": unredact(f["source"] or "", token_map),
            "question_id": f["question_id"], "note": f["note"], "flags": json.loads(f["flags"] or "[]"),
            "flagged": bool(f["flagged"]), "state": f["state"], "reviewed_by": f["reviewed_by"]}


def get_submission(sid):
    s = db.one("SELECT s.*, v.name AS venture_name FROM submissions s JOIN ventures v ON v.id=s.venture_id "
               "WHERE s.id=?", (sid,))
    if not s:
        return None
    tm = json.loads(s["token_map"] or "{}")
    fields = [_field_out(f, tm) for f in db.rows("SELECT * FROM fields WHERE submission_id=? ORDER BY id", (sid,))]
    answers = json.loads(s["answers"])
    return {
        "id": s["id"], "venture_id": s["venture_id"], "venture_name": s["venture_name"], "period": s["period"],
        "status": s["status"], "route_reason": s["route_reason"], "submitted_at": s["submitted_at"],
        "extractor": s["extractor"], "link_confirmed": bool(s["link_confirmed"]),
        "record_flags": json.loads(s["record_flags"] or "[]"), "fields": fields,
        "questions": [{"id": q, "text": QUESTION_BY_ID[q]["text"], "answer": answers.get(q, ""),
                       "model_saw": json.loads(s["redacted"]).get(q, "")} for q in QUESTION_BY_ID],
        "n_flagged": sum(1 for f in fields if f["flagged"]),
        "n_pending": sum(1 for f in fields if f["flagged"] and f["state"] == "pending"),
        "events": db.rows("SELECT ts,actor,action,detail FROM events WHERE submission_id=? ORDER BY id", (sid,)),
        "is_seed": bool(s["is_seed"]),
    }


def queue():
    out = []
    for s in db.rows("SELECT s.id, s.period, s.venture_id, s.status, s.submitted_at, v.name AS venture_name "
                     "FROM submissions s JOIN ventures v ON v.id=s.venture_id WHERE s.status='needs_review' "
                     "ORDER BY s.id"):
        flds = db.rows("SELECT flagged,state FROM fields WHERE submission_id=?", (s["id"],))
        s["n_flagged"] = sum(f["flagged"] for f in flds)
        s["n_pending"] = sum(1 for f in flds if f["flagged"] and f["state"] == "pending")
        out.append(s)
    return out


# --------------------------------------------------------------------------- review actions

def _field_row(sid, key):
    f = db.one("SELECT * FROM fields WHERE submission_id=? AND key=?", (sid, key))
    if not f:
        raise LookupError("No such field")
    sub = db.one("SELECT status FROM submissions WHERE id=?", (sid,))
    if sub["status"] != "needs_review":
        raise Conflict("This record is not waiting for review")
    return f


def confirm_field(sid, key, reviewer):
    f = _field_row(sid, key)
    if json.loads(f["value"]) is None:
        raise Conflict("There is no value to confirm. Enter one with Edit value.")
    db.run("UPDATE fields SET state='confirmed', final_value=value, reviewed_by=?, reviewed_at=? WHERE id=?",
           (reviewer, db.now(), f["id"]))
    db.log(reviewer, "confirmed_field", sid, f"{key} = {f['value']}")


def coerce_edit(key, raw):
    spec = FIELD_BY_KEY[key]
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise ValueError("Enter a value")
    kind = spec["kind"]
    if kind in ("integer", "number"):
        try:
            if isinstance(raw, str):
                raw = re.sub(r"[,$\s]", "", raw)
            val = float(raw)
        except ValueError:
            raise ValueError(f"{spec['label']} must be a number")
        val = int(round(val)) if kind == "integer" or val == int(val) else round(val, 2)
        if val < spec["min"] or val > spec["max"]:
            raise ValueError(f"{spec['label']} must be between {spec['min']:,} and {spec['max']:,}")
        return val
    val = str(raw).strip()
    if kind == "categorical" and val not in spec["allowed"]:
        raise ValueError(f"{val!r} is not an allowed value for {spec['label']}")
    return val


def edit_field(sid, key, raw, reviewer):
    f = _field_row(sid, key)
    new = coerce_edit(key, raw)
    sub = db.one("SELECT answers, token_map FROM submissions WHERE id=?", (sid,))
    answers = json.loads(sub["answers"])
    original = answers.get(f["question_id"], "")
    db.run("UPDATE fields SET state='edited', final_value=?, reviewed_by=?, reviewed_at=? WHERE id=?",
           (json.dumps(new), reviewer, db.now(), f["id"]))
    db.run("INSERT INTO corrections(submission_id,field_key,kind,original_text,landen_value,fixed_value,reviewer,created_at)"
           " VALUES(?,?,?,?,?,?,?,?)", (sid, key, "edit", original, f["value"], json.dumps(new), reviewer, db.now()))
    db.log(reviewer, "edited_field", sid, f"{key}: {f['value']} -> {json.dumps(new)}")
    return new


def tag_unclear(sid, key, note, reviewer):
    f = db.one("SELECT * FROM fields WHERE submission_id=? AND key=?", (sid, key))
    if not f:
        raise LookupError("No such field")
    answers = json.loads(db.one("SELECT answers FROM submissions WHERE id=?", (sid,))["answers"])
    db.run("INSERT INTO corrections(submission_id,field_key,kind,original_text,landen_value,fixed_value,note,reviewer,created_at)"
           " VALUES(?,?,?,?,?,?,?,?,?)", (sid, key, "question_unclear", answers.get(f["question_id"], ""), f["value"],
                                          None, note or "", reviewer, db.now()))
    db.log(reviewer, "tagged_question_unclear", sid,
           f"Question '{f['question_id']}' tagged unclear; survey owner notified (simulated). {note or ''}".strip())


def confirm_link(sid, reviewer):
    db.run("UPDATE submissions SET link_confirmed=1 WHERE id=?", (sid,))
    db.log(reviewer, "confirmed_venture_link", sid)


def approve_record(sid, reviewer):
    s = db.one("SELECT * FROM submissions WHERE id=?", (sid,))
    if not s:
        raise LookupError("No such record")
    if s["status"] != "needs_review":
        raise Conflict("This record is not waiting for review")
    pending = [f["key"] for f in db.rows("SELECT key FROM fields WHERE submission_id=? AND flagged=1 AND state='pending'", (sid,))]
    if pending:
        raise Conflict("Confirm or edit every flagged field first: " + ", ".join(pending))
    flags = json.loads(s["record_flags"] or "[]")
    if not s["link_confirmed"]:
        raise Conflict("Confirm the venture match first")
    nulls = [f["key"] for f in db.rows("SELECT key,value,final_value FROM fields WHERE submission_id=?", (sid,))
             if json.loads(f["final_value"] or f["value"]) is None]
    if nulls:
        raise Conflict("These fields still have no value: " + ", ".join(nulls) + ". Use Edit value.")
    db.run("UPDATE submissions SET status='approved' WHERE id=?", (sid,))
    db.log(reviewer, "approved_record", sid)
    post_to_crm(sid, reviewer)


# --------------------------------------------------------------------------- CRM + sponsor report

def crm_records():
    out = []
    for r in db.rows("SELECT c.*, v.name AS venture_name, v.cohort FROM crm_records c JOIN ventures v ON v.id=c.venture_id "
                     "ORDER BY v.name, c.period_order"):
        r["vals"] = json.loads(r["vals"])
        out.append(r)
    return out


def sponsor_report(cohort=None):
    latest = {}
    for r in crm_records():
        if cohort and r["cohort"] != cohort:
            continue
        latest[r["venture_id"]] = r          # ordered by period, so the last one wins
    rows = []
    for r in latest.values():
        trace = {}
        for f in db.rows("SELECT key, source, question_id FROM fields WHERE submission_id=?", (r["submission_id"],)):
            sub = db.one("SELECT token_map FROM submissions WHERE id=?", (r["submission_id"],))
            trace[f["key"]] = unredact(f["source"] or "", json.loads(sub["token_map"]))
        rows.append({"venture_id": r["venture_id"], "venture": r["venture_name"], "period": r["period"],
                     "submission_id": r["submission_id"], "posted_by": r["posted_by"], "vals": r["vals"], "trace": trace})
    inds, stages = {}, {}
    for r in rows:
        inds[r["vals"]["industry"]] = inds.get(r["vals"]["industry"], 0) + 1
        stages[r["vals"]["stage"]] = stages.get(r["vals"]["stage"], 0) + 1
    pending = db.one("SELECT COUNT(*) AS n FROM submissions WHERE status='needs_review'")["n"]
    return {"cohort": cohort, "ventures": len(rows),
            "total_funding_usd": sum(r["vals"]["funding_usd"] for r in rows),
            "total_revenue_usd": sum(r["vals"]["revenue_usd"] for r in rows),
            "total_employees": sum(r["vals"]["employees"] for r in rows),
            "by_industry": inds, "by_stage": stages, "rows": rows, "records_waiting_for_review": pending,
            "note": "Built only from approved records. Every value links to the founder's own words."}


def cohorts():
    return [r["cohort"] for r in db.rows("SELECT DISTINCT cohort FROM ventures ORDER BY cohort")]


# --------------------------------------------------------------------------- health, audit, evaluation

def health():
    s = db.get_settings()
    subs = db.rows("SELECT status FROM submissions")
    total = len(subs)
    auto = sum(1 for x in subs if x["status"] == "auto_approved")
    waiting = sum(1 for x in subs if x["status"] == "needs_review")
    reviewed = sum(1 for x in subs if x["status"] == "approved")
    went_to_person = waiting + reviewed
    fields_resolved = db.one("SELECT COUNT(*) AS n FROM fields WHERE state IN ('confirmed','edited')")["n"]
    edited = db.one("SELECT COUNT(*) AS n FROM fields WHERE state='edited'")["n"]
    audits = db.rows("SELECT * FROM audits WHERE created_at >= ?", ((datetime.now(timezone.utc) - timedelta(days=31)).isoformat(),))
    n_fields = len(FIELDS)
    wrong = sum(len(json.loads(a["field_errors"] or "[]")) for a in audits)
    acc = (1 - wrong / (len(audits) * n_fields)) if audits else None
    manual = total * s["manual_minutes"]
    # every record that has gone (or is waiting to go) to a person costs review time; auto-approved ones cost none
    landen = (waiting + reviewed) * s["review_minutes"] + len(audits) * s["audit_minutes"]
    reduction = (1 - landen / manual) if manual else None
    unclear = db.rows("SELECT original_text, field_key, note, created_at FROM corrections WHERE kind='question_unclear' ORDER BY id DESC")
    return {
        "settings": s, "extractor": extractor().name, "extractor_is_model": extractor().is_model,
        "total_submissions": total, "auto_approved": auto, "waiting": waiting, "approved_after_review": reviewed,
        "review_rate": (went_to_person / total) if total else None,
        "fields_changed_rate": (edited / fields_resolved) if fields_resolved else None,
        "fields_edited": edited, "fields_resolved": fields_resolved,
        "audit_records": len(audits), "audit_wrong_fields": wrong, "audit_accuracy": acc,
        "audit_min_sample": AUDIT_MIN_SAMPLE, "audit_target": AUDIT_TARGET,
        "time": {"manual_minutes": manual, "landen_minutes": landen, "reduction": reduction,
                 "basis": f"{s['manual_minutes']} min manual entry per submission (business case), "
                          f"{s['review_minutes']} min per human-reviewed record, {s['audit_minutes']} min per audit. "
                          "An estimate from stated assumptions, not a measurement."},
        "targets": {"time_reduction": 0.60, "accuracy": 0.95, "review_rate_year1": 0.30},
        "unclear_tags": unclear,
    }


def audit_sample(n=25, seed=None):
    audited = {a["submission_id"] for a in db.rows("SELECT submission_id FROM audits")}
    pool = [r["id"] for r in db.rows("SELECT id FROM submissions WHERE status='auto_approved'") if r["id"] not in audited]
    rnd = random.Random(seed)
    return sorted(rnd.sample(pool, min(n, len(pool))))


def record_audit(sid, wrong_fields, auditor):
    s = db.one("SELECT status FROM submissions WHERE id=?", (sid,))
    if not s or s["status"] != "auto_approved":
        raise Conflict("Only auto-approved records are audited")
    if db.one("SELECT id FROM audits WHERE submission_id=?", (sid,)):
        raise Conflict("Already audited")
    bad = [k for k in wrong_fields if k in FIELD_BY_KEY]
    db.run("INSERT INTO audits(submission_id,correct,auditor,field_errors,created_at) VALUES(?,?,?,?,?)",
           (sid, int(not bad), auditor, json.dumps(bad), db.now()))
    for k in bad:  # a miss the model and rules let through is the most valuable correction there is
        f = db.one("SELECT * FROM fields WHERE submission_id=? AND key=?", (sid, k))
        answers = json.loads(db.one("SELECT answers FROM submissions WHERE id=?", (sid,))["answers"])
        db.run("INSERT INTO corrections(submission_id,field_key,kind,original_text,landen_value,note,reviewer,created_at)"
               " VALUES(?,?,?,?,?,?,?,?)", (sid, k, "audit_miss", answers.get(f["question_id"], ""), f["value"],
                                           "Found wrong in monthly audit of an auto-approved record", auditor, db.now()))
    db.log(auditor, "audited", sid, f"wrong fields: {bad or 'none'}")
    h = health()
    rolled = False
    if h["audit_records"] >= AUDIT_MIN_SAMPLE and h["audit_accuracy"] is not None and h["audit_accuracy"] < AUDIT_TARGET:
        if db.get_settings()["mode"] != "full_review":
            db.set_setting("mode", "full_review")
            db.log("Landen", "rollback_to_full_review", None,
                   f"Audited accuracy {h['audit_accuracy']:.1%} < {AUDIT_TARGET:.0%} over {h['audit_records']} records")
            rolled = True
    return {"rolled_back": rolled, "audit_accuracy": h["audit_accuracy"]}


def _match(kind, got, want):
    if want is None or got is None:
        return want is None and got is None
    if kind == "short_text":
        a, b = str(got).lower().rstrip("…. "), str(want).lower().rstrip(". ")
        return b in a or a in b or difflib.SequenceMatcher(None, a, b).ratio() >= 0.6
    if kind in ("integer", "number"):
        return abs(float(got) - float(want)) < 0.5
    return str(got) == str(want)


def evaluate():
    """Score the extractor against the hand-labelled set, field by field, exactly as the
    Solution Design gates it: >=90% to enter shadow mode, >=95% to go live."""
    subs = db.rows("SELECT * FROM submissions WHERE gold IS NOT NULL ORDER BY id")
    per_field = {f["key"]: [0, 0] for f in FIELDS}
    per_kind, misses = {}, []
    for s in subs:
        gold = json.loads(s["gold"])
        fields, _, _, _ = run_extraction(json.loads(s["answers"]), s["contact_name"], s["contact_email"],
                                         s["venture_id"], s["period_order"])
        for f in fields:
            spec = FIELD_BY_KEY[f["key"]]
            ok = _match(spec["kind"], f["value"], gold.get(f["key"]))
            per_field[f["key"]][1] += 1
            per_field[f["key"]][0] += int(ok)
            k = per_kind.setdefault(spec["kind"], [0, 0])
            k[1] += 1
            k[0] += int(ok)
            if not ok:
                v = db.one("SELECT name FROM ventures WHERE id=?", (s["venture_id"],))
                misses.append({"submission_id": s["id"], "venture": v["name"], "period": s["period"], "field": f["key"],
                               "landen": f["value"], "gold": gold.get(f["key"]), "confidence": f["confidence"],
                               "caught_by_review": is_flagged(f, db.get_settings()["threshold"])})
    tot_ok = sum(v[0] for v in per_field.values())
    tot = sum(v[1] for v in per_field.values())
    overall = tot_ok / tot if tot else None
    fin_ok = sum(per_field[k][0] for k in ("revenue_usd", "funding_usd"))
    fin_n = sum(per_field[k][1] for k in ("revenue_usd", "funding_usd"))
    silent = [m for m in misses if not m["caught_by_review"]]
    return {
        "records": len(subs), "fields_scored": tot, "overall": overall,
        "financial_exact_match": fin_ok / fin_n if fin_n else None,
        "by_field": {k: {"correct": v[0], "total": v[1], "accuracy": v[0] / v[1] if v[1] else None, "label": FIELD_BY_KEY[k]["label"],
                         "kind": FIELD_BY_KEY[k]["kind"]} for k, v in per_field.items()},
        "by_kind": {k: {"correct": v[0], "total": v[1], "accuracy": v[0] / v[1]} for k, v in per_kind.items()},
        "misses": misses, "misses_not_flagged_for_review": len(silent),
        "gates": {"shadow": 0.90, "live": 0.95},
        "gate_status": ("live" if overall is not None and overall >= 0.95 else
                        "shadow" if overall is not None and overall >= 0.90 else "blocked"),
        "extractor": extractor().name,
        "caveat": "Scored on synthetic, hand-labelled sample data, not real incubator records.",
    }
