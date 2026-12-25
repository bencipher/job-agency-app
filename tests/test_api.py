import json
from unittest.mock import Mock
from sqlalchemy.exc import SQLAlchemyError

import httpx
import pytest
from fastapi.testclient import TestClient

from main import app


@pytest.fixture
def api(monkeypatch):
    for key, value in {"FEEDBACK_REPOSITORY": "test/repo", "FEEDBACK_GITHUB_TOKEN": "github",
                       "SENDNET_GROUP_ID": "group", "SENDNET_API_KEY": "sender"}.items():
        monkeypatch.setenv(key, value)
    requests = []
    replies = []

    def handle(request):
        requests.append(request)
        return replies.pop(0)

    with TestClient(app) as client, httpx.Client(transport=httpx.MockTransport(handle)) as mock:
        monkeypatch.setattr(app.state, "client", mock)
        yield client, requests, replies


@pytest.mark.parametrize("status", [201, 403])
def test_feedback(api, status, monkeypatch):
    store = Mock()
    monkeypatch.setattr("main.get_store", lambda: store)
    if status != 201:
        store.track_feedback.side_effect = SQLAlchemyError("tracker unavailable")
    client, calls, replies = api
    data = {"title": "Test", "body": "Description", "labels": "", "images": [],
            "contact": {"name": "Person", "phone": "", "email": "private@example.org"}}
    assert client.post("/api/feedback", json={**data, "images": ["http://invalid"]}).status_code == 400
    replies.extend([httpx.Response(201, json={"html_url": "issue", "comments_url": "comments", "state": "open"})])
    result = client.post("/api/feedback", json=data)
    assert result.status_code == 201 and result.json() == {"tracked": status == 201}
    assert len(calls) == 1 and b"private" not in calls[0].content
    assert store.track_feedback.call_args.kwargs["user_feedback_email"] == data["contact"]["email"]


def test_subscription(api):
    client, calls, replies = api
    data = {"name": "Test Person", "email": "test@example.org", "subscribe_imp": True, "subscribe_all": False}
    assert client.post("/api/subscribe", json={**data, "subscribe_imp": "true"}).status_code == 400
    assert client.post("/api/subscribe", content="invalid").status_code == 415
    assert not calls
    replies.extend([httpx.Response(201), httpx.Response(302)])
    assert client.post("/api/subscribe", json=data).status_code == 204
    assert json.loads(calls[0].content)["trigger_automation"] is False
    assert client.post("/api/subscribe", json=data).status_code == 502
