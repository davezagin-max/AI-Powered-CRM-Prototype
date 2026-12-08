"""Landen data dictionary: the single definition of every field, its type,
allowed values and owner. Mirrors Section 1 of the Solution Design
("data acquisition starts with the data dictionary")."""

DICTIONARY_VERSION = "1.0"
DATA_STEWARD = "Data steward (to be named by the incubator before build)"

TAXONOMY_INDUSTRY = [
    "Fintech", "Healthtech", "Software / SaaS", "Consumer Products",
    "Cleantech / Energy", "Edtech", "Hardware / Deep Tech",
    "Food & Agriculture", "Marketplace / E-commerce", "Media & Entertainment",
    "Other",
]

STAGES = ["Idea", "Prototype / MVP", "Launched, pre-revenue", "Early revenue", "Growth"]

# kind: categorical | number | integer | short_text   (evaluation is tracked per kind)
# financial: fields staff must be able to trace to the founder's words (slide 6)
FIELDS = [
    {"key": "industry", "label": "Industry", "kind": "categorical", "allowed": TAXONOMY_INDUSTRY,
     "financial": False, "question": "what_you_do",
     "help": "Incubator taxonomy. 'fintech', 'financial services' and 'payments' all map to Fintech."},
    {"key": "stage", "label": "Stage", "kind": "categorical", "allowed": STAGES,
     "financial": False, "question": "traction",
     "help": "Where the venture is today, from the founder's description of product and customers."},
    {"key": "revenue_usd", "label": "Revenue (this period)", "kind": "number", "unit": "USD",
     "financial": True, "question": "revenue", "min": 0, "max": 50_000_000,
     "help": "Revenue earned in the reporting period, in USD. Aspirations are not revenue."},
    {"key": "funding_usd", "label": "Funding raised (to date)", "kind": "number", "unit": "USD",
     "financial": True, "question": "funding", "min": 0, "max": 100_000_000,
     "help": "Cumulative outside funding closed, in USD. Must not fall quarter over quarter."},
    {"key": "employees", "label": "Employees (full-time)", "kind": "integer",
     "financial": False, "question": "team", "min": 0, "max": 500,
     "help": "Full-time team members. Contractors are not counted."},
    {"key": "founders", "label": "Founders (total)", "kind": "integer",
     "financial": False, "question": "team", "min": 1, "max": 6,
     "help": "Number of founders including the respondent. Names are never extracted."},
    {"key": "milestone", "label": "Key milestone", "kind": "short_text",
     "financial": False, "question": "milestone",
     "help": "One short phrase describing the biggest milestone this period."},
]
FIELD_BY_KEY = {f["key"]: f for f in FIELDS}

# The survey founders already fill in. Free text, as today (founders never see Landen).
QUESTIONS = [
    {"id": "what_you_do", "text": "What does your company do, and who is it for?"},
    {"id": "traction", "text": "Where are you with product and customers right now?"},
    {"id": "revenue", "text": "How is revenue going this period?"},
    {"id": "funding", "text": "Tell us about any funding you have raised or are raising."},
    {"id": "team", "text": "Who is on the team today?"},
    {"id": "milestone", "text": "What was your biggest milestone this period?"},
]
QUESTION_BY_ID = {q["id"]: q for q in QUESTIONS}

PERIODS = ["Intake", "Q1 update", "Q2 update", "Q3 update", "Q4 update"]
PERIOD_ORDER = {p: i for i, p in enumerate(PERIODS)}

# Confidence thresholds. A field is "flagged" (needs a person) below the review threshold.
LABELS = [("High", 0.85), ("Medium", 0.60), ("Low", 0.0)]


def label_for(conf: float) -> str:
    for name, floor in LABELS:
        if conf >= floor:
            return name
    return "Low"
