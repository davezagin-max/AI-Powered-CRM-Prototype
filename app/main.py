"""Landen prototype API (FastAPI). Slide 5: Ingestion -> Queue & extraction -> Human review -> Storage & reporting."""
from __future__ import annotations

import csv
import io
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db, pipeline, seed
from .dictionary import DATA_STEWARD, DICTIONARY_VERSION, FIELDS, PERIODS, QUESTIONS, STAGES, TAXONOMY_INDUSTRY

ROOT = Path(__file__).resolve().parent.parent
@asynccontextmanager
async def lifespan(_):
    db.init()
    if not db.rows("SELECT id FROM ventures LIMIT 1"):
        seed.load()
    yield


app = FastAPI(title="Landen prototype", version="0.1", lifespan=lifespan)


@app.exception_handler(pipeline.Conflict)
async def _conflict(_, exc):
    return JSONResponse({"detail": str(exc)}, status_code=409)


@app.exception_handler(LookupError)
async def _missing(_, exc):
    return JSONResponse({"detail": str(exc) or "Not found"}, status_code=404)


@app.exception_handler(ValueError)
async def _bad(_, exc):
    return JSONResponse({"detail": str(exc)}, status_code=422)


# ------------------------------------------------------------------ models
class SubmissionIn(BaseModel):
    venture_id: str | None = None
    venture_name: str | None = None
    period: str
    contact_name: str = ""
    contact_email: str = ""
    answers: dict[str, str]


class EditIn(BaseModel):
    value: str | int | float


class UnclearIn(BaseModel):
    note: str = ""


class AuditIn(BaseModel):
    wrong_fields: list[str] = Field(default_factory=list)


class SettingsIn(BaseModel):
    threshold: float | None = Field(default=None, ge=0.5, le=0.99)
    mode: str | None = None
    review_minutes: int | None = Field(default=None, ge=1, le=120)


def reviewer() -> str:
    return db.get_settings()["reviewer"]


# ------------------------------------------------------------------ read
@app.get("/api/meta")
def meta():
    return {"dictionary_version": DICTIONARY_VERSION, "steward": DATA_STEWARD, "fields": FIELDS,
            "questions": QUESTIONS, "periods": PERIODS, "industries": TAXONOMY_INDUSTRY, "stages": STAGES,
            "ventures": db.rows("SELECT id,name,cohort FROM ventures ORDER BY name"),
            "extractor": pipeline.extractor().name, "extractor_is_model": pipeline.extractor().is_model,
            "settings": db.get_settings()}


@app.get("/api/queue")
def queue():
    return pipeline.queue()


@app.get("/api/submissions/{sid}")
def submission(sid: int):
    s = pipeline.get_submission(sid)
    if not s:
        raise HTTPException(404, "No such submission")
    return s


@app.get("/api/submissions")
def submissions():
    return db.rows("SELECT s.id, s.period, s.status, s.venture_id, v.name AS venture_name FROM submissions s "
                   "JOIN ventures v ON v.id=s.venture_id ORDER BY s.id DESC")


@app.get("/api/crm")
def crm():
    return pipeline.crm_records()


@app.get("/api/report")
def report(cohort: str | None = None):
    return {**pipeline.sponsor_report(cohort or None), "cohorts": pipeline.cohorts()}


@app.get("/api/health")
def health():
    return pipeline.health()


@app.get("/api/corrections")
def corrections():
    return db.rows("SELECT c.*, v.name AS venture_name FROM corrections c JOIN submissions s ON s.id=c.submission_id "
                   "JOIN ventures v ON v.id=s.venture_id ORDER BY c.id DESC")


@app.get("/api/events")
def events(limit: int = 100):
    return db.rows("SELECT * FROM events ORDER BY id DESC LIMIT ?", (min(limit, 500),))


# ------------------------------------------------------------------ write
@app.post("/api/submissions", status_code=201)
def create_submission(body: SubmissionIn):
    sid = pipeline.ingest(body.answers, body.period, body.venture_id, body.venture_name,
                          body.contact_name, body.contact_email)
    return pipeline.get_submission(sid)


@app.post("/api/submissions/{sid}/fields/{key}/confirm")
def confirm(sid: int, key: str):
    pipeline.confirm_field(sid, key, reviewer())
    return pipeline.get_submission(sid)


@app.post("/api/submissions/{sid}/fields/{key}/edit")
def edit(sid: int, key: str, body: EditIn):
    pipeline.edit_field(sid, key, body.value, reviewer())
    return pipeline.get_submission(sid)


@app.post("/api/submissions/{sid}/fields/{key}/unclear")
def unclear(sid: int, key: str, body: UnclearIn):
    pipeline.tag_unclear(sid, key, body.note, reviewer())
    return pipeline.get_submission(sid)


@app.post("/api/submissions/{sid}/confirm-link")
def confirm_link(sid: int):
    pipeline.confirm_link(sid, reviewer())
    return pipeline.get_submission(sid)


@app.post("/api/submissions/{sid}/approve")
def approve(sid: int):
    pipeline.approve_record(sid, reviewer())
    return pipeline.get_submission(sid)


@app.get("/api/audit/sample")
def audit_sample(n: int = 25):
    ids = pipeline.audit_sample(n)
    return [pipeline.get_submission(i) for i in ids]


@app.post("/api/audit/{sid}")
def audit(sid: int, body: AuditIn):
    return pipeline.record_audit(sid, body.wrong_fields, reviewer())


@app.post("/api/evaluate")
def evaluate():
    return pipeline.evaluate()


@app.post("/api/settings")
def settings(body: SettingsIn):
    cur = db.get_settings()
    h = pipeline.health()
    if body.threshold is not None and body.threshold != cur["threshold"]:
        if body.threshold < cur["threshold"]:  # loosening: only while audited accuracy holds
            ok = (h["audit_accuracy"] is not None and h["audit_records"] >= pipeline.AUDIT_MIN_SAMPLE
                  and h["audit_accuracy"] >= pipeline.AUDIT_TARGET)
            if not ok:
                raise pipeline.Conflict(
                    f"The confidence bar can only be loosened while audited accuracy is at least "
                    f"{pipeline.AUDIT_TARGET:.0%} over {pipeline.AUDIT_MIN_SAMPLE}+ audited records.")
        db.set_setting("threshold", body.threshold)
        db.log(reviewer(), "threshold_changed", None, f"{cur['threshold']} -> {body.threshold}")
    if body.mode is not None and body.mode != cur["mode"]:
        if body.mode not in ("live", "full_review"):
            raise ValueError("mode must be 'live' or 'full_review'")
        db.set_setting("mode", body.mode)
        db.log(reviewer(), "mode_changed", None, f"{cur['mode']} -> {body.mode}")
    if body.review_minutes is not None and body.review_minutes != cur["review_minutes"]:
        db.set_setting("review_minutes", body.review_minutes)
        db.log(reviewer(), "assumption_changed", None, f"review_minutes {cur['review_minutes']} -> {body.review_minutes}")
    return db.get_settings()


@app.post("/api/reset")
def reset():
    db.reset()
    seed.load()
    return {"ok": True}


# ------------------------------------------------------------------ exports
def _csv(rows_, cols):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in rows_:
        w.writerow([r.get(c, "") for c in cols])
    return PlainTextResponse(buf.getvalue(), media_type="text/csv")


@app.get("/api/export/crm.csv")
def export_crm():
    rows_ = []
    for r in pipeline.crm_records():
        rows_.append({"venture_id": r["venture_id"], "venture": r["venture_name"], "period": r["period"],
                      "posted_by": r["posted_by"], "submission_id": r["submission_id"], **r["vals"]})
    return _csv(rows_, ["venture_id", "venture", "period", *[f["key"] for f in FIELDS], "posted_by", "submission_id"])


@app.get("/api/export/corrections.csv")
def export_corrections():
    return _csv(corrections(), ["id", "submission_id", "venture_name", "field_key", "kind", "original_text",
                                "landen_value", "fixed_value", "note", "reviewer", "created_at"])


@app.get("/api/export/report.csv")
def export_report(cohort: str | None = None):
    rep = pipeline.sponsor_report(cohort or None)
    rows_ = [{"venture_id": r["venture_id"], "venture": r["venture"], "period": r["period"], **r["vals"],
              "revenue_source": r["trace"].get("revenue_usd", ""), "funding_source": r["trace"].get("funding_usd", "")}
             for r in rep["rows"]]
    return _csv(rows_, ["venture_id", "venture", "period", *[f["key"] for f in FIELDS], "revenue_source", "funding_source"])


app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")
