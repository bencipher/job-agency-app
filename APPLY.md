# V0 application access

Anyone may browse. Signed-in users can start unlimited applications. Each explicit click requests one navigation. There is no recurring quota, monthly counter or submission automation.

## Runtime contract

- Configure Auth0 Universal Login with sign-up enabled, SPA callback at /callback, allowed web origin and logout return at the site origin. Configure the custom API for RS256 access tokens with a distinct audience and the Auth0 access token profile that includes azp. Supply VITE_AUTH0_DOMAIN (hostname only), VITE_AUTH0_CLIENT_ID, VITE_AUTH0_CALLBACK_URL and VITE_AUTH0_AUDIENCE at frontend build time. These are public identifiers. No Auth0 client secret belongs in the SPA.
- Use POSTGRES_URI with a dedicated jobfindr API role and private tunnel or verified remote TLS. Allow SELECT only for the catalog fields mapped by apply_service/store.py. Allow SELECT/INSERT/DELETE on job_access.apply_grants and INSERT on job_access.feedback. Keep all ingestion privileges and DDL out of FastAPI.
- Require ETL Alembic head 0003_direct_catalog before directing traffic here. Job IDs are canonical UUIDs. Legacy external IDs are not translated.
- Match JOBFINDR_STALE_AFTER_HOURS to the ETL (default 72). A valid HTTPS destination must be a verified direct ATS URL on an approved host. Review and optionally configure exact additional comma-separated employer hostnames with APPLY_EMPLOYER_HOSTS. No wildcards.
- Run FastAPI as described in README.md. Configure AUTH0_DOMAIN, AUTH0_CLIENT_ID and AUTH0_AUDIENCE on the backend. The VITE_ identifiers above belong to the frontend only.

## Verification

POST /api/apply/{job_id} accepts an Auth0 bearer access token. A 204 sets a Secure, HttpOnly, SameSite=Strict cookie for at most 45 seconds. Only its digest is stored. GET consumes the grant atomically and rechecks current eligible revision, Nigeria eligibility, status, freshness, deadline and destination before a no-store 303. The employer URL is necessarily visible to the authorized browser at redirect time. Unused grants expire and are cleaned on subsequent successful starts. No application history is kept by the grant table.

Run python -m pytest tests/test_apply.py with the sibling ETL repository, its test dependencies and the backend development requirements installed. The fixture applies ETL migrations to temporary SQLite. For deployment verification use an approved test account, check signup, login, logout, expired session, blocked and repeated access, private DB network access and a real published job. Do not log Authorization, Cookie, Set-Cookie or Location.
