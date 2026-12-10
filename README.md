# Landen: AI-powered CRM for startup incubators

**Live demo:** https://landen-prototype.vercel.app (sample data only; it resets when the server restarts)

Working prototype of **Landen** for IS 4495 (Business Strategy & AI), Group 9. It follows the Business Case, the
Solution Design and the slide deck: founder survey text goes in, a review queue and clean CRM records come out.

> All ventures, founders and numbers are **synthetic sample data**. Nothing here is a measured result.

## What Landen is

Startup incubators and accelerators collect progress updates from founders through surveys and emails. The answers are
messy free text ("we did about 40k last quarter, hoping for $1M next year"), and staff spend hours retyping them into a CRM
before they can report to sponsors. Landen is an AI-powered layer that sits between the survey and the CRM and does the
reading, while people keep control of what gets saved.

**How it works, in plain terms**

1. **Collect:** a founder's survey answer or update comes in.
2. **Protect:** names, emails, phone numbers and links are masked before any AI sees the text.
3. **Extract:** the AI pulls out seven facts: industry, stage, revenue, funding, employees, founders and a milestone.
   Every value must point back to the exact words the founder wrote, and a missing value stays empty instead of being guessed.
4. **Check:** rules catch what an AI should not decide alone: hopes versus facts, funding that goes down, numbers that
   do not fit the stage, and text that tries to give the AI instructions.
5. **Route:** each field gets a confidence score. Clean, high-confidence records post to the CRM automatically; everything
   else goes to a person in a review queue, next to the founder's own words.
6. **Approve:** a person confirms or fixes the flagged fields. Every correction is logged.
7. **Report:** sponsor reports are built only from approved records, and each number traces back to the founder's words.

**Keeping it trustworthy:** a monthly audit spot-checks auto-approved records, the system falls back to full human review
if audited accuracy drops below 95%, and the confidence bar can only be loosened while accuracy holds.

**Screens:** Review queue, New submission, CRM & sponsor report, Health & audit, Evaluation.

**Stack:** FastAPI + SQLite (stand-in for Postgres) + a plain JavaScript front end. Optional Gemini 2.5 Flash extraction;
the default is an offline rule-based stand-in so it runs anywhere with no key.

## Status and honest limits

This is a class prototype, not a product. The default extractor is not a real LLM, the time-saved figure (about 71%) is an
estimate from stated assumptions, the evaluation uses 14 hand-labelled synthetic records, and the Gemini path has not been run
against the real API. Details are in "What is stand-in, simplified or out of scope" below.

## Run it

```bash
./run.sh                 # installs 4 packages, serves http://localhost:8000
# or: pip install -r requirements.txt && python3 -m uvicorn app.main:app --port 8000
python3 -m pytest -q     # 28 tests
```

The app seeds itself on first start (14 sample submissions across 9 ventures). **Reset demo data** in the header restores it.

By default it runs **offline** with a rule-based stand-in for the LLM, so it works anywhere with no key. To use the
proposed model from the slides:

```bash
export GEMINI_API_KEY=...        # optional: GEMINI_MODEL=gemini-2.5-flash (the default, pinned)
./run.sh
```

The header chip always shows which extractor is live. The Gemini path is covered by tests against a mocked HTTP
transport (request contents, malformed replies, outages, fabricated excerpts). **It has not been run against the real API.**

## Suggested 3-minute demo

1. **Review queue → Brightline Labs, Q1 update.** The founder wrote that they are *hoping* to hit $1M; Landen read
   $1,000,000 but scored it Low and said why. Edit it, confirm Employees, approve. The fix lands in the correction log.
   Open *What the model saw* to show names and contact details stripped.
2. **Review queue → Northwind Health.** Prompt-injection text in a free-text answer is flagged and treated as data.
3. **Review queue → Moss Outdoor Co., Q2.** Cumulative funding fell against last quarter's approved record, so a rule caught it.
4. **New submission → load the three examples.** Hope-not-revenue goes to review, the clean record auto-posts, the injection is blocked.
5. **Evaluation → Run.** 93.9% on the labelled set: clears the 90% shadow gate, **not** the 95% go-live gate. One wrong
   industry would still have auto-approved (Harvest Loop), which is exactly what the monthly audit is for.
6. **Health & audit → Draw audit sample.** Tick wrong fields on five records and the system drops to full-review mode
   and refuses to loosen the confidence bar.
7. **CRM & sponsor report.** Built only from approved records, every value expands to the founder's own words.

## How it maps to the course documents

| Source | What was built |
|---|---|
| Slide 3, 5: Collect → Extract & validate → Review & approve → CRM | `POST /api/submissions` → `extract.py` + `rules.py` → review queue → `crm_records` |
| Slide 5: FastAPI, Postgres | FastAPI app; SQLite stands in for Cloud SQL (`db.py`). Cloud Run, Cloud Tasks and Vertex AI are not used |
| Slide 4: Gemini 2.5 Flash, few-shot, fixed schema, nulls, source excerpts | `GeminiExtractor` (JSON schema, 2 worked examples, version pinned); null stays null; every value needs a verified excerpt |
| Slide 6: no invented values | A value with no matching excerpt in the founder's words is capped at 30% confidence and flagged |
| Slide 6: no direct AI writes | Only records that are high confidence **and** pass every rule post automatically; all other writes need a named person. Every write is in the audit trail |
| Slide 6: no founder ranking | Nothing scores or compares founders |
| Design §1: data dictionary | `dictionary.py`: 7 fields, types, allowed values, taxonomy |
| Design §1: names never go into the prompt | `redact()` masks names, emails, phones, URLs; the model request is tested to contain none |
| Design §1: rules decide what the LLM shouldn't | Type/range, taxonomy, hope-vs-fact, decreasing cumulative funding, stage-vs-revenue, injection screen |
| Design §1: 90% to shadow, 95% to go live, short text tracked separately | **Evaluation** tab, with a per-kind breakdown and a "would a person have seen this miss?" column |
| Design §1: monthly audit of 25 random auto-approved records, rollback under 95% | **Health & audit**: sampling, per-field audit, automatic switch to full review |
| Design §1: every correction logged with original text, Landen's answer and the fix | `corrections` table, shown in the UI and exportable as CSV |
| Design §3: founder's words beside each value, "question unclear" tag | Review queue layout (Figure 2 in the Solution Design) |
| Design §3: loosen the bar only while audited accuracy holds | `/api/settings` refuses to lower the threshold unless audited accuracy ≥95% over 5+ records |
| Design §4: rubber-stamping | Approve stays disabled until a person has confirmed or edited each flagged field |
| Business case §3: fuzzy entity resolution | No venture ID on the survey → fuzzy name match, and a person confirms |
| Business case: sponsor reports in ≤2 days, traceable | Sponsor report from approved records only, each value expands to the founder's words, CSV export |

## What is stand-in, simplified or out of scope

- **The default extractor is not an LLM.** It is regex and keyword rules written to behave like one on this sample
  data. Its accuracy numbers say nothing about Gemini. Run the Evaluation tab with a real key to get that number.
- **Time saved is an estimate from assumptions** (30 min manual per submission from the business case, 15 min per reviewed record,
  2 min per audit; the review time is editable). It is not measured, and the sponsor-report turnaround is not measured at all.
- Evaluation uses 14 synthetic records labelled by hand by the builder, not the ~100 real labelled responses the plan calls for.
- Redaction is best-effort pattern matching. A real deployment should use a DLP service and the vendor's zero-retention DPA.
- Not built: Qualtrics/Google Forms connectors, HubSpot/Airtable sync, Slack/email digest, authentication and roles,
  tenant isolation, shadow mode, the quarterly prompt-tuning workflow, and the multi-user data steward role.
  The reviewer is a fixed "Program manager" identity.
- "Survey owner notified" for *question unclear* is simulated (logged only).
- One business-case/slide tension to confirm with the team: slide 6 says staff approve *financial fields*, while the
  Solution Design auto-posts high-confidence records. The prototype follows the Solution Design. To require review of
  every financial field instead, flag them in `rules.py` (`f["financial"]` is already set on each field).

## Layout

```
app/dictionary.py   data dictionary, taxonomy, survey questions
app/extract.py      redaction, MockExtractor, GeminiExtractor
app/rules.py        validation, source verification, injection screen
app/pipeline.py     ingest/route, review actions, CRM, audit, health, evaluation
app/seed.py         synthetic ventures, submissions and hand labels
app/main.py         FastAPI routes and CSV exports
static/             single-page UI (no build step)
tests/              28 tests
```

## Deploy to Vercel

`pyproject.toml` points Vercel at `app.main:app`. From this folder:

```bash
npx vercel@latest deploy --temporary   # no account needed; prints a claim URL to keep it live
# or, with your account:
npx vercel@latest login && npx vercel@latest --prod
```

On Vercel the database lives in `/tmp`, which is per-instance and ephemeral: each cold start re-seeds the sample data,
and edits made on one instance may not show on another. That is fine for a walkthrough, not for real use. If you set
`GEMINI_API_KEY` on a public URL, anyone who opens it can spend your quota through *New submission*.
