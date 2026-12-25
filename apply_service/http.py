"""Auth0 authorization and the job-specific redirect handshake."""
from functools import lru_cache
import os
import re
import time

import jwt
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from threading import Lock

from .store import ApplyStore, ATS_HOSTS


_pool_lock = Lock()


def get_store():
    with _pool_lock:
        return _shared_store()


@lru_cache(maxsize=1)
def _shared_store():
    url = make_url(os.environ["POSTGRES_URI"])
    if (url.get_backend_name() not in ("postgresql", "postgres") or url.database != "jobfindr"
            or not url.host or set(url.query) - {"sslmode", "sslrootcert", "sslcert", "sslkey"}):
        raise ValueError("Invalid Apply database")
    if url.host not in ("localhost", "127.0.0.1", "::1") and url.query.get("sslmode") != "verify-full":
        raise ValueError("Verified TLS required")
    engine = create_engine(url.set(drivername="postgresql+psycopg"), pool_size=2, max_overflow=0,
                           pool_timeout=5, pool_pre_ping=True,
                           connect_args={"connect_timeout": 5, "options": "-c statement_timeout=5000"}, hide_parameters=True)
    custom = {h.strip().lower() for h in os.getenv("APPLY_EMPLOYER_HOSTS", "").split(",")
              if re.fullmatch(r"[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", h.strip())}
    return ApplyStore(engine, ATS_HOSTS | custom, int(os.getenv("JOBFINDR_STALE_AFTER_HOURS", "72")))


@lru_cache(maxsize=1)
def jwks(issuer):
    return jwt.PyJWKClient(issuer + ".well-known/jwks.json", timeout=5)


def authenticate(header):
    if not header or len(header) > 16384 or not header.startswith("Bearer "):
        return 0
    token = header[7:]
    domain = os.environ["AUTH0_DOMAIN"]
    audience = os.environ["AUTH0_AUDIENCE"]
    client_id = os.environ["AUTH0_CLIENT_ID"]
    if not re.fullmatch(r"[a-zA-Z0-9.-]+", domain) or not audience or not client_id or audience == client_id:
        raise ValueError("Invalid Auth0 configuration")
    issuer = "https://" + domain + "/"
    try:
        key = jwks(issuer).get_signing_key_from_jwt(token)
        claims = jwt.decode(token, key.key, algorithms=["RS256"], audience=audience, issuer=issuer,
                            options={"require": ["exp", "iat", "sub", "azp"]})
    except jwt.PyJWKClientConnectionError:
        raise
    except jwt.PyJWTError:
        return 0
    if (claims["azp"] != client_id or not claims["sub"] or claims["sub"].endswith("@clients")
            or claims.get("gty") == "client-credentials"):
        return 0
    return min(45, int(claims["exp"] - time.time()))


def apply(method, path, headers, store_provider=get_store, verify=authenticate):
    match = re.fullmatch(r"/api/apply/([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})", path)
    if not match:
        return 404, {}
    job_id = match[1]
    name = "__Host-apply-" + job_id

    def cookie(value, age):
        return {"Set-Cookie": f"{name}={value}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age={age}"}

    if method == "POST":
        ttl = verify(headers.get("Authorization"))
        if ttl < 1:
            return 401, {"WWW-Authenticate": "Bearer"}
        expires_at = time.time() + ttl
        token = store_provider().issue(job_id, expires_at)
        ttl = int(expires_at - time.time())
        if ttl < 1:
            return 401, {"WWW-Authenticate": "Bearer"}
        return (204, cookie(token, ttl)) if token else (410, {})
    if method != "GET":
        return 405, {"Allow": "POST, GET"}
    if "prefetch" in (headers.get("Sec-Purpose", "") + headers.get("Purpose", "")).lower():
        return 403, {}
    token = next((part.strip()[len(name)+1:] for part in headers.get("Cookie", "").split(";")
                  if part.strip().startswith(name + "=")), "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return 401, {}
    status, destination = store_provider().consume(job_id, token)
    extra = cookie("", 0)
    if status == 303:
        extra["Location"] = destination
    return status, extra
