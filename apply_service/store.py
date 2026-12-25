"""Narrow ORM mappings for the V0 service. DDL belongs to the ETL Alembic migrations."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import re
import secrets
from urllib.parse import urlsplit

from sqlalchemy import Boolean, Column, DateTime, String, JSON, Text, delete, func, select, or_
from sqlalchemy.orm import DeclarativeBase, Session


class Base(DeclarativeBase):
    pass


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = {"schema": "catalog"}
    id = Column(String, primary_key=True)
    company_id = Column(String)
    created_at = Column(DateTime(timezone=True))
    active_state = Column(String)
    current_revision_id = Column(String)
    last_verified_at = Column(DateTime(timezone=True))


class Revision(Base):
    __tablename__ = "job_revisions"
    __table_args__ = {"schema": "catalog"}
    revision_id = Column(String, primary_key=True)
    job_id = Column(String)
    nigeria_applicable = Column(Boolean)
    application_deadline = Column(String)
    deadline_at = Column(DateTime(timezone=True))
    v0_eligible = Column(Boolean)
    title = Column(Text)
    summary = Column(Text)
    work_locations = Column(JSON)
    global_remote = Column(Boolean)
    sponsorship_available = Column(Boolean)
    relocation_supported = Column(Boolean)
    experience_level = Column(String)
    commitment_type = Column(String)
    specialization_tags = Column(JSON)
    skills = Column(JSON)
    requirements = Column(JSON)
    benefits = Column(JSON)
    responsibilities = Column(JSON)


class Company(Base):
    __tablename__ = "companies"
    __table_args__ = {"schema": "catalog"}
    id = Column(String, primary_key=True)
    canonical_name = Column(Text)
    description = Column(Text)
    industry = Column(String)
    company_size_band = Column(String)


class Listing(Base):
    __tablename__ = "job_source_listings"
    __table_args__ = {"schema": "catalog"}
    id = Column(String, primary_key=True)
    job_id = Column(String)
    source_status = Column(String)
    verified_on_ats = Column(Boolean)
    is_aggregator = Column(Boolean)
    last_seen_at = Column(DateTime(timezone=True))
    private_application_url = Column(String)


class FeedbackRecord(Base):
    __tablename__ = "feedback"
    __table_args__ = {"schema": "job_access"}
    issue_url = Column(Text, primary_key=True)
    comments_url = Column(Text, nullable=False)
    issue_status = Column(Text, nullable=False)
    issue_title = Column(Text, nullable=False)
    user_full_name = Column(Text)
    user_feedback_email = Column(Text)
    user_phone = Column(Text)


class Grant(Base):
    __tablename__ = "apply_grants"
    __table_args__ = {"schema": "job_access"}
    digest = Column(String(64), primary_key=True)
    job_id = Column(String(36))
    revision_id = Column(String(36))
    expires_at = Column(DateTime(timezone=True))


ATS_HOSTS = frozenset({
    "jobs.ashbyhq.com", "boards.greenhouse.io", "job-boards.greenhouse.io",
    "boards.eu.greenhouse.io", "job-boards.eu.greenhouse.io",
    "jobs.lever.co", "jobs.eu.lever.co", "apply.workable.com", "jobs.smartrecruiters.com",
})


def safe_destination(url, hosts):
    if not url or len(url) > 4096 or not url.isascii() or re.search(r"[\x00-\x20\x7f\\]", url):
        return False
    try:
        parts = urlsplit(url)
        return parts.scheme == "https" and parts.netloc.lower() in hosts and len(parts.path.strip("/")) > 0
    except ValueError:
        return False


def digest(token):
    return sha256(token.encode("ascii")).hexdigest()


class ApplyStore:
    def __init__(self, engine, hosts=ATS_HOSTS, stale_hours=72):
        self.engine = engine
        self.hosts = hosts
        self.max_age = timedelta(hours=stale_hours)

    def visible(self, *columns):
        """One current, fresh direct destination per job, before filtering and pagination."""
        now = datetime.now(timezone.utc)
        cutoff = now - self.max_age
        approved = "|".join(re.escape(h) for h in sorted(self.hosts))
        destination = Listing.private_application_url
        best = (select(Listing.id)
                .where(Listing.job_id == Job.id, Listing.source_status == "open",
                       Listing.verified_on_ats.is_(True), Listing.is_aggregator.is_(False),
                       Listing.last_seen_at >= cutoff, func.length(destination) <= 4096,
                       func.lower(destination).regexp_match(r"^https://(" + approved + r")/+[^/?#\\ ]"),
                       ~destination.regexp_match(r"[^!-~]|\\"))
                .order_by(Listing.last_seen_at.desc(), Listing.id).limit(1)
                .correlate(Job).scalar_subquery())
        return (select(*columns).select_from(Job)
                .join(Revision, Revision.revision_id == Job.current_revision_id)
                .join(Company, Company.id == Job.company_id)
                .join(Listing, Listing.id == best)
                .where(Revision.job_id == Job.id, Job.active_state == "open",
                       Job.last_verified_at >= cutoff, Revision.nigeria_applicable.is_(True),
                       Revision.v0_eligible.is_(True),
                       or_(Revision.application_deadline.is_(None), Revision.deadline_at > now)))

    def _active(self, session, job_id):
        statement = self.visible(Job.current_revision_id, Listing.private_application_url)
        row = session.execute(statement.where(Job.id == job_id)).first()
        if not row or not safe_destination(row[1], self.hosts):
            return None
        return row

    def track_feedback(self, **fields):
        with Session(self.engine) as session, session.begin():
            session.add(FeedbackRecord(**fields))

    def issue(self, job_id, expires_at):
        with Session(self.engine) as session, session.begin():
            row = self._active(session, job_id)
            if not row:
                return None
            session.execute(delete(Grant).where(Grant.expires_at <= func.now()))
            token = secrets.token_urlsafe(32)
            session.add(Grant(digest=digest(token), job_id=job_id, revision_id=row[0],
                              expires_at=datetime.fromtimestamp(expires_at, timezone.utc)))
            return token

    def consume(self, job_id, token):
        with Session(self.engine) as session, session.begin():
            revision = session.scalar(
                delete(Grant).where(Grant.digest == digest(token), Grant.job_id == job_id,
                                    Grant.expires_at > func.now()).returning(Grant.revision_id)
            )
            if not revision:
                return 401, None
            row = self._active(session, job_id)
            if not row or row[0] != revision:
                return 410, None
            return 303, row[1]
