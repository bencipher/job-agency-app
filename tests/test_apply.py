"""Offline integration with the sibling ETL migrations and synthetic Auth0 identities."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import os
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
from sqlalchemy import update

from apply_service.http import apply, authenticate
from apply_service.store import ApplyStore, Job, Revision, Listing, Grant

ETL = Path(__file__).resolve().parents[2] / "jobfindr-etl"
sys.path.insert(0, str(ETL))
from jobfindr_etl.normalization import normalize_raw_job
from jobfindr_etl.schemas import RawJobEnvelope, SourceConfig
from jobfindr_etl.store import make_sqlite_store


class ApplyTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        etl = make_sqlite_store(str(Path(temp.name) / "sample.sqlite"))
        self.addCleanup(etl.close)
        self.engine = etl.engine.execution_options(schema_translate_map={
            "catalog": None, "ingestion": None, "job_access": None,
        })
        with self.engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            for script in sorted((ETL / "alembic/versions").glob("000[123]_*.py")):
                runpy.run_path(str(script))["upgrade"]()
        source = SourceConfig(source_key="lever:sample", adapter="lever", board_token="sample")
        etl.upsert_job_source(source)
        self.url = "https://jobs.lever.co/sample/1/apply"
        record = normalize_raw_job(RawJobEnvelope(
            source_key=source.source_key, adapter="lever", source_record_id="1", company_raw="Sample",
            title_raw="Backend Engineer", location_raw="Remote - Nigeria", description_raw="Build services.",
            posting_url="https://jobs.lever.co/sample/1", application_url=self.url, verified_on_ats=True, raw_hash="a",
        ))
        result = etl.commit_job(etl.start_run("manual", "daily"), record, {})
        self.job = result.job_id
        self.path = "/api/apply/" + self.job
        self.store = ApplyStore(self.engine)

    def change(self, model, **fields):
        with self.engine.begin() as conn:
            conn.execute(update(model).values(**fields))

    def request(self, method, headers, path=None):
        return apply(method, path or self.path, headers, lambda: self.store,
                     lambda value: 45 if value == "Bearer test" else 0)

    def issue(self):
        status, headers = self.request("POST", {"Authorization": "Bearer test"})
        self.assertEqual(status, 204)
        self.assertNotIn("Location", headers)
        self.assertIn("Secure; HttpOnly; SameSite=Strict", headers["Set-Cookie"])
        return {"Cookie": headers["Set-Cookie"].split(";")[0]}

    def test_public_catalog_and_filters(self):
        from fastapi.testclient import TestClient
        from main import app
        from apply_service.store import Company
        from sqlalchemy import event

        self.change(Company, industry="Technology", description="See https://example.org/private")
        self.change(Revision, requirements=["See https://example.org/private"], skills=["Python"],
                    experience_level="Senior", commitment_type="Contract")
        with patch("main.get_store", return_value=self.store), TestClient(app) as client:
            calls = []
            event.listen(self.engine, "before_cursor_execute", lambda *args: calls.append(args[2]))
            result = client.get("/api/jobs?q=python+engineer&industry=Technology&commit=Contract&exp=Senior")
            self.assertEqual(len(calls), 1)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()[0]["id"], self.job)
            self.assertNotIn("private", result.text)
            self.assertNotIn("application_link", result.text)
            self.assertNotIn(self.url, result.text)
            self.assertEqual(client.get("/api/jobs?id=" + self.job).json(), result.json()[0])
            self.assertEqual(client.get("/api/jobs?filter=industry").json(), [{"industry": "Technology"}])
            for params in ("page=2", "industry=Other", "q=%25", "q=absent"):
                self.assertEqual(client.get("/api/jobs?" + params).json(), [])
            for params in ("size=51", "page=0", "sort=0", "filter=raw", "id=a&id=b", "id=invalid"):
                self.assertEqual(client.get("/api/jobs?" + params).status_code, 400)

    def test_visibility_matches_apply(self):
        from fastapi.testclient import TestClient
        from main import app

        with patch("main.get_store", return_value=self.store), TestClient(app) as client:
            for model, field, bad, good in [
                (Revision, "nigeria_applicable", False, True),
                (Revision, "v0_eligible", False, True),
                (Revision, "application_deadline", "unparseable", None),
                (Listing, "is_aggregator", True, False),
                (Listing, "verified_on_ats", False, True),
                (Listing, "private_application_url", "https://untrusted.invalid/apply", self.url),
                (Job, "active_state", "closed", "open"),
            ]:
                with self.subTest(field=field):
                    self.change(model, **{field: bad})
                    self.assertEqual(client.get("/api/jobs").json(), [])
                    self.assertEqual(client.get("/api/jobs?id=" + self.job).status_code, 404)
                    self.assertEqual(self.request("POST", {"Authorization": "Bearer test"})[0], 410)
                    self.change(model, **{field: good})

    def test_one_job_with_two_live_sources(self):
        from sqlalchemy import insert, select
        from jobfindr_etl.db.models import JobSourceListingORM
        from uuid import uuid4
        with self.engine.begin() as conn:
            data = dict(conn.execute(select(JobSourceListingORM.__table__)).mappings().one())
            data.update(id=str(uuid4()), external_job_id="other",
                        canonical_source_job_url="https://jobs.lever.co/sample/2")
            conn.execute(insert(JobSourceListingORM).values(**data))
            self.assertEqual(conn.execute(self.store.visible(Job.id)).scalars().all(), [self.job])

    def test_feedback_persists_in_private_schema(self):
        from apply_service.store import FeedbackRecord
        from sqlalchemy import select
        self.store.track_feedback(issue_url="issue", comments_url="comments", issue_status="open",
                                  issue_title="problem", user_feedback_email="test@example.org")
        with self.engine.connect() as conn:
            self.assertEqual(conn.scalar(select(FeedbackRecord.user_feedback_email)), "test@example.org")

    def test_fastapi_handshake(self):
        from fastapi.testclient import TestClient
        from main import app

        with patch("main.apply", lambda method, path, headers: self.request(method, headers, path)), TestClient(app, base_url="https://testserver",
                                                            follow_redirects=False) as client:
            self.assertEqual(client.get(self.path).status_code, 401)
            post = client.post(self.path, headers={"Authorization": "Bearer test"})
            self.assertEqual(post.status_code, 204)
            cookie = {"Cookie": post.headers["Set-Cookie"].split(";")[0]}
            redirect = client.get(self.path)
            self.assertEqual(redirect.status_code, 303)
            self.assertEqual(redirect.headers["Location"], self.url)
            self.assertEqual(client.get(self.path, headers=cookie).status_code, 401)
            for response in (post, redirect):
                self.assertEqual(response.headers["Cache-Control"], "private, no-store")
                self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
                self.assertNotIn(self.url.encode(), response.content)

    def test_no_quota_and_no_replay(self):
        for _ in range(5):
            cookie = self.issue()
            self.assertEqual(self.request("GET", cookie), (303, {"Set-Cookie": cookie["Cookie"].split("=")[0]
                + "=; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=0", "Location": self.url}))
            self.assertEqual(self.request("GET", cookie)[0], 401)

    def test_race(self):
        cookie = self.issue()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(lambda _: self.request("GET", cookie)[0], range(2))), [303, 401])

    def test_closure_and_expiry(self):
        cookie = self.issue()
        self.change(Grant, expires_at=datetime(2001, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(self.request("GET", cookie)[0], 401)
        cookie = self.issue()
        self.change(Job, active_state="closed")
        self.assertEqual(self.request("GET", cookie)[0], 410)

    def test_no_anonymous_or_prefetch_release(self):
        self.assertEqual(self.request("POST", {})[0], 401)
        self.assertEqual(self.request("GET", {})[0], 401)
        cookie = self.issue()
        self.assertEqual(self.request("GET", {**cookie, "Purpose": "prefetch"})[0], 403)
        self.assertEqual(self.request("GET", cookie, self.path + "?x=1")[0], 404)
        self.assertEqual(self.request("GET", cookie)[0], 303)

    def test_recheck_eligibility(self):
        for model, field, bad, good in [
            (Revision, "nigeria_applicable", False, True),
            (Revision, "application_deadline", "2000-01-01", None),
            (Revision, "v0_eligible", False, True),
            (Listing, "private_application_url", "https://unapproved.invalid/job", self.url),
            (Listing, "source_status", "closed", "open"),
            (Listing, "verified_on_ats", False, True),
            (Job, "last_verified_at", datetime(2000, 1, 1), datetime.now(timezone.utc)),
        ]:
            with self.subTest(field=field):
                cookie = self.issue()
                self.change(model, **{field: bad})
                self.assertEqual(self.request("GET", cookie)[0], 410)
                self.assertEqual(self.request("POST", {"Authorization": "Bearer test"})[0], 410)
                self.change(model, **{field: good})


class AuthTests(TestCase):
    @patch.dict(os.environ, AUTH0_DOMAIN="example.invalid", AUTH0_CLIENT_ID="web",
                AUTH0_AUDIENCE="apply")
    @patch("apply_service.http.jwks")
    def test_only_signed_user_access_tokens(self, jwks):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwks.return_value.get_signing_key_from_jwt.return_value.key = key.public_key()
        now = int(time.time())
        claims = dict(iss="https://example.invalid/", sub="auth0|sample", aud="apply", azp="web",
                      iat=now, exp=now + 300)
        def verify(**changes):
            return authenticate("Bearer " + jwt.encode({**claims, **changes}, key, algorithm="RS256"))
        self.assertEqual(verify(), 45)
        for changes in [dict(aud="another"), dict(iss="other"), dict(exp=now-1),
                        dict(azp="other"), dict(sub="service@clients"), dict(gty="client-credentials")]:
            self.assertEqual(verify(**changes), 0)
