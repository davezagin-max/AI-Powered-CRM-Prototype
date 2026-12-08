import os, tempfile
_tmp = tempfile.mkdtemp()
os.environ["LANDEN_DB"] = os.path.join(_tmp, "test.db")
os.environ.pop("GEMINI_API_KEY", None)

import pytest
from fastapi.testclient import TestClient
from app import db, pipeline, seed
from app.extract import MockExtractor
from app.main import app


@pytest.fixture()
def client():
    pipeline.set_extractor(MockExtractor())   # before seeding, so no test inherits another's extractor
    db.reset()
    seed.load()
    with TestClient(app) as c:
        yield c


GOOD = dict(what_you_do="We build scheduling software for dental clinics.", traction="We have 40 paying clinics.",
            revenue="We earned $38k in revenue this quarter.", funding="We raised $200k in total.",
            team="Four full-time employees. Founding team of two.", milestone="Launched online booking.")
