# Jobfindr V0 API

Use Python 3.12. From this directory create a virtual environment, install requirements.txt and run the local server.

    python -m venv .venv
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt
    .\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8101 --env-file .env --no-access-log

Use the keys in .env.example to configure the existing .env without overwriting it. The command sets the port explicitly. The old Django settings, AUTH0_CLIENT_SECRET, AUTH0_SECRET, APP_BASE_URL and PORT are unused. Use the same SPA client ID, domain and custom API identifier in both apps. Auth0 handles login and signup in the SPA. FastAPI verifies the access token on Apply. See APPLY.md for privileges and migration prerequisites.

- GET /api/health reports process liveness only.
- GET /api/jobs searches PostgreSQL directly with stable pagination, exact filter values, and one statement per request. Search requires all terms, prioritizes title matches and escapes SQL wildcards.
- POST and GET /api/apply/{job_id} share the same current-revision eligibility, verified direct destination, freshness and deadline rules. Only a valid single-use grant may redirect. Both paths use POSTGRES_URI for a dedicated API role. Apply migration 0003_direct_catalog separately with explicit owner authorization.
- POST /api/feedback and POST /api/subscribe preserve the existing public V0 forms. Configure FEEDBACK_REPOSITORY (owner/repo), FEEDBACK_GITHUB_TOKEN, SENDNET_API_KEY and SENDNET_GROUP_ID. Contact fields go only to job_access.feedback. The browser uploads screenshots directly to Cloudinary. Apply edge rate limits before public rollout.

## Deployment gate

Keep both apps behind the same browser origin. Vite proxies /api to loopback for development. Before replacing the existing deployment, confirm the HTTPS FastAPI origin and insert a Vercel rewrite from /api/:path* to that origin plus /api/:path* ahead of the SPA fallback. Preserve Authorization, cookies and 303 Location. Disable caching and upstream redirect following. Test with an approved account and published UUID before cutover. Never route tokens to a guessed hostname.

## Offline tests

Install requirements-dev.txt and keep the sibling jobfindr-etl checkout available. Run .\.venv\Scripts\python.exe -m pytest -q. Tests use migrated temporary SQLite, synthetic identities and mocked providers. No production access is required.
