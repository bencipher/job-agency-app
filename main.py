"""Same-origin V0 API. Run uvicorn main:app --env-file .env --port 8101."""
from contextlib import asynccontextmanager
import os
import re
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field

from apply_service.http import apply, get_store
from listings import jobs as public_jobs
from sqlalchemy.exc import SQLAlchemyError


@asynccontextmanager
async def lifespan(app):
    with httpx.Client(timeout=10, follow_redirects=False) as client:
        app.state.client = client
        yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def protect(request: Request, call_next):
    if request.url.path in ("/api/subscribe", "/api/feedback") and request.method == "POST":
        if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
            return Response(status_code=415)
        length = request.headers.get("content-length", "")
        if not length.isdigit() or len(length) > 6 or int(length) > 65536:
            return Response(status_code=413)
    response = await call_next(request)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    return Response(status_code=400)


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/jobs")
def jobs(request: Request):
    try:
        return public_jobs(get_store(), request.query_params)
    except (KeyError, ValueError, SQLAlchemyError):
        raise HTTPException(503, "Listings temporarily unavailable") from None


@app.api_route("/api/apply/{job_id}", methods=["POST", "GET"])
def start(request: Request):
    try:
        status, headers = apply(request.method, request.url.path, request.headers)
        message = {401: "Return to the job and sign in again.", 410: "This job is no longer available."}
        return Response(message.get(status, ""), status_code=status, headers=headers, media_type="text/plain")
    except Exception:
        return Response("Application temporarily unavailable.", status_code=503, media_type="text/plain")


class Input(BaseModel):
    model_config = ConfigDict(strict=True, str_strip_whitespace=True)


class Contact(Input):
    name: str = Field(max_length=254)
    email: str = Field(max_length=254)
    phone: str = Field(max_length=254)


class Feedback(Input):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=6000)
    labels: Literal["", "Design suggestion", "Documentation", "Errors and Bugs", "Feature Requests", "Things to consider"]
    images: list[str] = Field(max_length=5)
    contact: Contact | None = None


@app.post("/api/feedback", status_code=201)
def feedback(data: Feedback, request: Request):
    if any(len(url) > 500 or not re.fullmatch(r"https://res\.cloudinary\.com/[a-zA-Z0-9_./-]+", url)
           for url in data.images):
        raise HTTPException(400)
    repo, token = os.getenv("FEEDBACK_REPOSITORY", ""), os.getenv("FEEDBACK_GITHUB_TOKEN")
    if not token or not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise HTTPException(503)
    client = request.app.state.client
    try:
        db = get_store()
    except (KeyError, ValueError, SQLAlchemyError):
        raise HTTPException(503) from None
    try:
        response = client.post(f"https://api.github.com/repos/{repo}/issues",
            headers={"Authorization": "Bearer " + token}, json={
                "title": data.title, "labels": [data.labels] if data.labels else [],
                "body": "\n\n".join([data.body, *(f"![Screenshot]({url})" for url in data.images)])})
    except httpx.HTTPError:
        raise HTTPException(502) from None
    if response.status_code != 201:
        raise HTTPException(502)
    # GitHub already created the issue. Do not encourage resubmission if tracking fails.
    try:
        issue, contact = response.json(), data.contact
        db.track_feedback(**{
            "user_full_name": contact.name or None if contact else None,
            "user_feedback_email": contact.email or None if contact else None,
            "user_phone": contact.phone or None if contact else None,
            "issue_title": data.title, "issue_url": issue["html_url"],
            "comments_url": issue["comments_url"], "issue_status": issue["state"]})
    except (KeyError, ValueError, TypeError, SQLAlchemyError):
        return {"tracked": False}
    return {"tracked": True}


class Subscription(Input):
    name: str = Field(min_length=1, max_length=150)
    email: str = Field(max_length=254, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    subscribe_all: bool
    subscribe_imp: bool


@app.post("/api/subscribe")
def subscribe(data: Subscription, request: Request):
    if not (data.subscribe_all or data.subscribe_imp):
        raise HTTPException(400)
    token, group = os.getenv("SENDNET_API_KEY"), os.getenv("SENDNET_GROUP_ID")
    if not token or not group:
        raise HTTPException(503)
    first, *rest = data.name.split()
    try:
        response = request.app.state.client.post("https://api.sender.net/v2/subscribers",
            headers={"Authorization": "Bearer " + token, "Accept": "application/json"},
            json={"email": data.email, "firstname": first, "lastname": " ".join(rest),
                  "subscribe_to_all_updates": int(data.subscribe_all),
                  "subscribe_to_major_updates": int(data.subscribe_imp),
                  "groups": [group], "trigger_automation": False})
    except httpx.HTTPError:
        raise HTTPException(502) from None
    return Response(status_code=204 if response.status_code in (200, 201) else 502)
