"""Allowlisted V0 responses. The public SELECT never fetches private application URLs."""
import re

from fastapi import HTTPException
from sqlalchemy import Text, case, cast, or_
from sqlalchemy.orm import Session

from apply_service.store import Company, Job, Revision

FILTERS = {"industry": Company.industry, "commitment_type": Revision.commitment_type,
           "experience_level": Revision.experience_level}
COLUMNS = (Job.id, Job.created_at, Revision.title, Revision.summary, Revision.work_locations,
           Revision.global_remote, Revision.specialization_tags, Revision.skills,
           Revision.sponsorship_available, Revision.relocation_supported,
           Revision.experience_level, Revision.commitment_type, Revision.requirements,
           Revision.benefits, Revision.responsibilities, Company.canonical_name,
           Company.description, Company.industry, Company.company_size_band)


def clean(value):
    if isinstance(value, str):
        return re.sub(r"(?:https?://|//|www\.)[^\s<>]+", "[link removed]", value, flags=re.I)


def strings(values):
    return list(filter(None, map(clean, values))) if isinstance(values, list) else []


def project(row):
    tags = list(dict.fromkeys(strings(row.specialization_tags) + strings(row.skills)))[:8]
    badge = ("Visa Sponsorship" if row.sponsorship_available else
             "Relocation Supported" if row.relocation_supported else None)
    if badge and badge not in tags:
        tags.insert(0, badge)
    location = ", ".join(strings(row.work_locations)) or ("Remote (Worldwide)" if row.global_remote else None)
    return {
        "id": row.id, "created_at": row.created_at, "job_title": clean(row.title),
        "job_overview": clean(row.summary), "work_location": location, "tags": tags,
        "commitment_type": clean(row.commitment_type), "experience_level": clean(row.experience_level),
        "job_requirement": strings(row.requirements), "job_benefits": strings(row.benefits),
        "job_responsibilities": strings(row.responsibilities),
        "company": {"company_name": clean(row.canonical_name), "company_description": clean(row.description),
                    "industry": clean(row.industry), "company_size": clean(row.company_size_band)},
    }


def jobs(store, query):
    page, size, sort = query.get("page", "1"), query.get("size", "10"), query.get("sort", "1")
    key, field = query.get("id"), query.get("filter")
    if (len(query.multi_items()) != len(query) or any(len(v) > 150 for v in query.values())
            or not re.fullmatch("[1-9][0-9]{0,3}", page)
            or not re.fullmatch("[1-9]|[1-4][0-9]|50", size) or sort not in ("1", "-1")
            or (key is not None and not re.fullmatch("[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", key))
            or (field is not None and field not in FILTERS)):
        raise HTTPException(400)
    with Session(store.engine) as session:
        if field:
            column = FILTERS[field]
            stmt = store.visible(column).where(column.is_not(None)).distinct().order_by(column)
            return [{field: clean(v)} for v in session.scalars(stmt) if v]
        stmt = store.visible(*COLUMNS)
        if key:
            row = session.execute(stmt.where(Job.id == key)).first()
            if not row:
                raise HTTPException(404)
            return project(row)
        for name, column in (("exp", Revision.experience_level), ("commit", Revision.commitment_type),
                             ("industry", Company.industry)):
            if value := query.get(name):
                stmt = stmt.where(column == value)
        words = list(dict.fromkeys(query.get("q", "").split()))
        if len(words) > 12:
            raise HTTPException(400)
        if words:
            searchable = (Revision.title, Company.canonical_name, Revision.summary,
                          cast(Revision.skills, Text), cast(Revision.specialization_tags, Text))
            for word in words:
                stmt = stmt.where(or_(*(c.icontains(word, autoescape=True) for c in searchable)))
            stmt = stmt.order_by(case((Revision.title.icontains(" ".join(words), autoescape=True), 0), else_=1))
        order = Job.created_at if sort == "1" else Revision.title
        stmt = stmt.order_by(order.desc(), Job.id).offset((int(page) - 1) * int(size)).limit(int(size))
        return [project(row) for row in session.execute(stmt)]
