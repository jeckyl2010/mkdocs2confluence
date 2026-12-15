"""Tests for ConfluenceClient using httpx mock transport."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from mkdocs_to_confluence.loader.config import ConfluenceConfig
from mkdocs_to_confluence.publisher.client import ConfluenceClient, ConfluenceError
from mkdocs_to_confluence.publisher.http_retry import http_request_with_retry
from mkdocs_to_confluence.publisher.models import DescendantPage

# ── Helpers ───────────────────────────────────────────────────────────────────


def _make_config(token: str = "test-token") -> ConfluenceConfig:
    return ConfluenceConfig(
        base_url="https://example.atlassian.net",
        space_key="TECH",
        email="user@example.com",
        token=token,
    )


def _json_response(data: object, status_code: int = 200) -> httpx.Response:
    return httpx.Response(
        status_code,
        content=json.dumps(data).encode(),
        headers={"Content-Type": "application/json"},
    )


class _MockTransport(httpx.BaseTransport):
    """Simple transport that returns pre-configured responses in order."""

    def __init__(self, *responses: httpx.Response) -> None:
        self._responses = list(responses)
        self.requests: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if len(self._responses) == 1:
            return self._responses[0]
        return self._responses[len(self.requests) - 1]


# ── get_space_id ──────────────────────────────────────────────────────────────


def test_get_space_id_returns_id() -> None:
    payload = {"results": [{"id": "42", "key": "TECH"}]}
    transport = _MockTransport(_json_response(payload))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        space_id = client.get_space_id("TECH")
    assert space_id == "42"


def test_get_space_id_not_found_raises() -> None:
    payload = {"results": []}
    transport = _MockTransport(_json_response(payload))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        with pytest.raises(ConfluenceError, match="TECH"):
            client.get_space_id("TECH")


def test_get_space_id_error_response_raises() -> None:
    transport = _MockTransport(_json_response({"message": "Unauthorized"}, status_code=401))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        with pytest.raises(ConfluenceError, match="401"):
            client.get_space_id("TECH")


def test_get_space_id_from_page_returns_id() -> None:
    payload = {"id": "999", "spaceId": "42", "title": "Parent Page"}
    transport = _MockTransport(_json_response(payload))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        space_id = client.get_space_id_from_page("999")
    assert space_id == "42"


def test_get_space_id_from_page_missing_raises() -> None:
    payload = {"id": "999", "title": "Parent Page"}  # no spaceId field
    transport = _MockTransport(_json_response(payload))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        with pytest.raises(ConfluenceError, match="spaceId"):
            client.get_space_id_from_page("999")


def test_base_url_with_trailing_wiki_is_stripped() -> None:
    """base_url ending in /wiki must not produce double /wiki in requests."""
    payload = {"id": "999", "spaceId": "42", "title": "Parent Page"}
    transport = _MockTransport(_json_response(payload))
    config = ConfluenceConfig(
        base_url="https://example.atlassian.net/wiki",
        space_key="TECH",
        email="user@example.com",
        token="tok",
    )
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.get_space_id_from_page("999")
    url = str(transport.requests[0].url)
    assert "/wiki/wiki/" not in url
    assert url.endswith("/wiki/api/v2/pages/999")





# ── set_page_labels ───────────────────────────────────────────────────────────


def test_set_page_labels_posts_new_labels() -> None:
    """When page has no existing labels, POST the new ones."""
    transport = _MockTransport(
        _json_response({"results": []}),     # GET existing labels → empty
        _json_response([{"name": "arch"}]),  # POST new labels
    )
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.set_page_labels("42", ("arch", "api"))
    assert transport.requests[0].method == "GET"
    post_body = json.loads(transport.requests[1].content)
    assert {"prefix": "global", "name": "arch"} in post_body
    assert {"prefix": "global", "name": "api"} in post_body


def test_set_page_labels_removes_old_labels_first() -> None:
    """Existing labels are deleted before new ones are applied."""
    transport = _MockTransport(
        _json_response({"results": [{"name": "old-tag"}]}),  # GET existing
        _json_response({}),   # DELETE old-tag
        _json_response([]),   # POST new labels
    )
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.set_page_labels("42", ("new-tag",))
    assert transport.requests[1].method == "DELETE"
    assert "old-tag" in str(transport.requests[1].url)


def test_set_page_labels_skips_post_when_empty() -> None:
    """No POST is made when labels tuple is empty."""
    transport = _MockTransport(
        _json_response({"results": []}),  # GET existing → empty
    )
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.set_page_labels("42", ())
    assert len(transport.requests) == 1  # only GET, no POST


# ── set_page_status ───────────────────────────────────────────────────────────


def test_set_page_status_sends_put() -> None:
    """set_page_status fetches available states then PUTs {name, color} to /content/{id}/state."""
    # First request: GET /content/42/state/available (returns empty → fallback)
    # Second request: PUT /content/42/state
    available_resp = httpx.Response(200, json={"spaceContentStates": [], "customContentStates": []})
    put_resp = httpx.Response(200, json={})
    transport = _MockTransport(available_resp, put_resp)
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.set_page_status("42", "in-progress")
    assert len(transport.requests) == 2
    assert transport.requests[0].method == "GET"
    assert "/content/42/state/available" in str(transport.requests[0].url)
    req = transport.requests[1]
    assert req.method == "PUT"
    assert "/content/42/state" in str(req.url)
    import json
    body = json.loads(req.content)
    # Fallback: name + default colour (no matching space state)
    assert body["name"] == "In Progress"
    assert "color" in body


def test_set_page_status_uses_space_state_when_matched() -> None:
    """set_page_status sends {id, name, color} and ?status=current query param."""
    space_states = [{"id": 1, "name": "In Progress", "color": "#2684ff"}]
    available_resp = httpx.Response(200, json={"spaceContentStates": space_states, "customContentStates": []})
    put_resp = httpx.Response(200, json={})
    transport = _MockTransport(available_resp, put_resp)
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.set_page_status("42", "in-progress")
    import json
    put_req = transport.requests[1]
    body = json.loads(put_req.content)
    assert body == {"id": 1, "name": "In Progress", "color": "#2684ff"}
    assert "status=current" in str(put_req.url)


def test_set_page_status_caches_space_states() -> None:
    """Space states are fetched only once even when set_page_status is called twice."""
    space_states = [{"id": 0, "name": "Rough Draft", "color": "#97a0af"}]
    available_resp = httpx.Response(200, json={"spaceContentStates": space_states, "customContentStates": []})
    put_resp = httpx.Response(200, json={})
    transport = _MockTransport(available_resp, put_resp, put_resp)
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.set_page_status("42", "rough-draft")
        client.set_page_status("99", "rough-draft")
    # Only one GET (cached), two PUTs
    gets = [r for r in transport.requests if r.method == "GET"]
    puts = [r for r in transport.requests if r.method == "PUT"]
    assert len(gets) == 1
    assert len(puts) == 2


def test_set_page_full_width_creates_property_when_absent() -> None:
    """When GET returns 404, a POST is made to create the property."""
    responses = [
        httpx.Response(404, text="not found"),  # GET — property doesn't exist
        httpx.Response(200, json={}),            # POST — create property
    ]
    transport = _MockTransport(*responses)
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.set_page_full_width("42")
    assert transport.requests[0].method == "GET"
    assert transport.requests[1].method == "POST"


def test_set_page_full_width_updates_property_when_present() -> None:
    """When GET returns 200, a PUT is made with version + 1."""
    existing = {"key": "content-appearance-published", "value": "default", "version": {"number": 3}}
    responses = [
        httpx.Response(200, json=existing),  # GET — property exists
        httpx.Response(200, json={}),        # PUT — update property
    ]
    transport = _MockTransport(*responses)
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.set_page_full_width("42")
    assert transport.requests[1].method == "PUT"
    import json
    body = json.loads(transport.requests[1].content)
    assert body["version"]["number"] == 4


def test_set_page_full_width_writes_nothing_when_already_full_width() -> None:
    """A page that is already full-width costs one GET and no write."""
    existing = {"key": "content-appearance-published", "value": "full-width", "version": {"number": 3}}
    transport = _MockTransport(httpx.Response(200, json=existing))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.set_page_full_width("42")
    assert [r.method for r in transport.requests] == ["GET"]


# ── get/set_content_hash ──────────────────────────────────────────────────────


def test_get_content_hash_returns_stored_value() -> None:
    prop = {"key": "mk2conf-content-hash", "value": "abc123", "version": {"number": 1}}
    transport = _MockTransport(_json_response(prop))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        result = client.get_content_hash("42")
    assert result == "abc123"
    assert "/content/42/property/mk2conf-content-hash" in transport.requests[0].url.path


def test_get_content_hash_returns_none_on_404() -> None:
    transport = _MockTransport(httpx.Response(404, text="not found"))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        result = client.get_content_hash("42")
    assert result is None


def test_get_content_hash_returns_none_on_error() -> None:
    transport = _MockTransport(httpx.Response(500, text="oops"))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        result = client.get_content_hash("42")
    assert result is None


def test_set_content_hash_creates_property_when_absent() -> None:
    responses = [
        httpx.Response(404, text="not found"),  # GET — absent
        httpx.Response(200, json={}),           # POST — create
    ]
    transport = _MockTransport(*responses)
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.set_content_hash("42", "deadbeef")
    assert transport.requests[0].method == "GET"
    assert transport.requests[1].method == "POST"
    body = json.loads(transport.requests[1].content)
    assert body["key"] == "mk2conf-content-hash"
    assert body["value"] == "deadbeef"
    assert body["version"]["number"] == 1


def test_set_content_hash_updates_property_when_present() -> None:
    existing = {"key": "mk2conf-content-hash", "value": "old", "version": {"number": 2}}
    responses = [
        httpx.Response(200, json=existing),  # GET — present
        httpx.Response(200, json={}),        # PUT — update
    ]
    transport = _MockTransport(*responses)
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.set_content_hash("42", "newdeadbeef")
    assert transport.requests[1].method == "PUT"
    body = json.loads(transport.requests[1].content)
    assert body["value"] == "newdeadbeef"
    assert body["version"]["number"] == 3


def test_get_attachment_hashes_returns_stored_map() -> None:
    prop = {"key": "mk2conf-attachment-hashes", "value": {"a.pdf": "abc"}, "version": {"number": 1}}
    transport = _MockTransport(_json_response(prop))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        result = client.get_attachment_hashes("42")
    assert result == {"a.pdf": "abc"}
    assert "/content/42/property/mk2conf-attachment-hashes" in transport.requests[0].url.path


def test_get_attachment_hashes_returns_empty_on_404() -> None:
    transport = _MockTransport(httpx.Response(404, text="not found"))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        result = client.get_attachment_hashes("42")
    assert result == {}


def test_set_attachment_hashes_creates_property_with_map_value() -> None:
    responses = [
        httpx.Response(404, text="not found"),  # GET — absent
        httpx.Response(200, json={}),           # POST — create
    ]
    transport = _MockTransport(*responses)
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.set_attachment_hashes("42", {"a.pdf": "abc"})
    body = json.loads(transport.requests[1].content)
    assert body["key"] == "mk2conf-attachment-hashes"
    assert body["value"] == {"a.pdf": "abc"}


def test_find_page_returns_page_dict() -> None:
    page = {"id": "99", "spaceId": "42", "title": "My Page", "version": {"number": 3}}
    payload = {"results": [page]}
    transport = _MockTransport(_json_response(payload))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        result = client.find_page("42", "My Page")
    assert result is not None
    assert result["id"] == "99"


def test_find_page_uses_space_scoped_endpoint() -> None:
    """find_page must use /spaces/{id}/pages so the API enforces space scope server-side."""
    payload = {"results": [{"id": "99", "title": "My Page", "version": {"number": 1}}]}
    transport = _MockTransport(_json_response(payload))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.find_page("42", "My Page")
    req = transport.requests[0]
    assert "/spaces/42/pages" in str(req.url)
    assert "body-format" not in str(req.url)


def test_find_folder_in_space_escapes_quotes_in_cql() -> None:
    transport = _MockTransport(_json_response({"results": []}))
    with ConfluenceClient(_make_config()) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.find_folder_in_space("42", 'Say "hi" \\ bye')
    cql = transport.requests[0].url.params["cql"]
    assert cql == 'type=folder AND title="Say \\"hi\\" \\\\ bye" AND space="TECH"'


def test_find_page_returns_none_on_empty_results() -> None:
    payload = {"results": []}
    transport = _MockTransport(_json_response(payload))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        result = client.find_page("42", "Nonexistent")
    assert result is None


# ── create_page ───────────────────────────────────────────────────────────────


def test_create_page_sends_correct_body() -> None:
    returned_page = {"id": "101", "title": "New Page", "version": {"number": 1}}
    transport = _MockTransport(_json_response(returned_page, status_code=200))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        result = client.create_page("42", "New Page", "<p>Hello</p>")
    assert result["id"] == "101"
    req = transport.requests[0]
    body = json.loads(req.content)
    assert body["title"] == "New Page"
    assert body["spaceId"] == "42"
    assert body["body"]["representation"] == "storage"
    assert body["body"]["value"] == "<p>Hello</p>"


def test_create_page_with_parent_id() -> None:
    returned_page = {"id": "102", "title": "Child", "version": {"number": 1}}
    transport = _MockTransport(_json_response(returned_page))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.create_page("42", "Child", "<p>body</p>", parent_id="77")
    req = transport.requests[0]
    body = json.loads(req.content)
    assert body["parentId"] == "77"


def test_create_page_error_raises() -> None:
    transport = _MockTransport(_json_response({"error": "bad"}, status_code=400))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        with pytest.raises(ConfluenceError, match="400"):
            client.create_page("42", "Fail", "<p/>")


# ── update_page ───────────────────────────────────────────────────────────────


def test_update_page_sends_correct_version() -> None:
    returned_page = {"id": "99", "title": "Updated", "version": {"number": 4}}
    transport = _MockTransport(_json_response(returned_page))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        result = client.update_page("99", "Updated", "<p>new</p>", version=4)
    assert result["version"]["number"] == 4
    req = transport.requests[0]
    body = json.loads(req.content)
    assert body["version"]["number"] == 4
    assert body["title"] == "Updated"


def test_update_page_sets_minor_edit() -> None:
    """minorEdit=True prevents Confluence from spamming page watchers."""
    returned_page = {"id": "99", "title": "Updated", "version": {"number": 2}}
    transport = _MockTransport(_json_response(returned_page))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.update_page("99", "Updated", "<p>new</p>", version=2)
    body = json.loads(transport.requests[0].content)
    assert body["version"]["minorEdit"] is True


def test_update_page_includes_id_in_body() -> None:
    """Confluence v2 PUT /pages/{id} requires id in the request body."""
    returned_page = {"id": "99", "title": "Updated", "version": {"number": 2}}
    transport = _MockTransport(_json_response(returned_page))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.update_page("99", "Updated", "<p>new</p>", version=2)
    body = json.loads(transport.requests[0].content)
    assert body["id"] == "99"


def test_update_page_error_raises() -> None:
    transport = _MockTransport(_json_response({"error": "conflict"}, status_code=409))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        with pytest.raises(ConfluenceError, match="409"):
            client.update_page("99", "Title", "<p/>", version=2)


# ── list_attachments ──────────────────────────────────────────────────────────


def test_list_attachments_uses_v2_endpoint() -> None:
    """list_attachments must call the v2 /pages/{id}/attachments endpoint."""
    payload = {"results": [{"title": "diagram.png", "id": "att1"}]}
    transport = _MockTransport(_json_response(payload))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        result = client.list_attachments("99")
    req = transport.requests[0]
    assert "/wiki/api/v2/pages/99/attachments" in str(req.url)
    assert result == {"diagram.png": {"title": "diagram.png", "id": "att1"}}


def test_list_attachments_returns_name_map() -> None:
    payload = {
        "results": [
            {"title": "image.png", "id": "a1"},
            {"title": "chart.svg", "id": "a2"},
        ]
    }
    transport = _MockTransport(_json_response(payload))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        result = client.list_attachments("99")
    assert set(result.keys()) == {"image.png", "chart.svg"}


# ── upload_attachment ─────────────────────────────────────────────────────────


def test_upload_attachment_uses_multipart_content_type(tmp_path: Path) -> None:
    """The upload request must use multipart/form-data, not application/json."""
    img = tmp_path / "photo.png"
    img.write_bytes(b"\x89PNG\r\n")
    # First response: list_attachments (empty), second: the upload itself
    transport = _MockTransport(
        _json_response({"results": []}),
        _json_response({"results": []}, status_code=200),
    )
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.upload_attachment("99", img, "photo.png")
    req = transport.requests[1]  # second request is the upload
    content_type = req.headers.get("content-type", "")
    assert "multipart/form-data" in content_type, (
        f"Expected multipart/form-data but got: {content_type!r}"
    )


def test_upload_attachment_sends_no_check_token(tmp_path: Path) -> None:
    img = tmp_path / "img.png"
    img.write_bytes(b"PNG")
    transport = _MockTransport(
        _json_response({"results": []}),
        _json_response({"results": []}, status_code=200),
    )
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.upload_attachment("99", img, "img.png")
    req = transport.requests[1]
    assert req.headers.get("x-atlassian-token") == "no-check"


def test_upload_attachment_updates_existing(tmp_path: Path) -> None:
    """When attachment already exists, PUT to the existing attachment's data endpoint."""
    img = tmp_path / "img.png"
    img.write_bytes(b"PNG")
    existing = {"results": [{"title": "img.png", "id": "att-42"}]}
    transport = _MockTransport(
        _json_response(existing),
        _json_response({"id": "att-42"}, status_code=200),
    )
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.upload_attachment("99", img, "img.png")
    upload_req = transport.requests[1]
    assert "/attachment/att-42/data" in str(upload_req.url)


def test_upload_attachment_error_raises(tmp_path: Path) -> None:
    img = tmp_path / "img.png"
    img.write_bytes(b"PNG")
    transport = _MockTransport(
        _json_response({"results": []}),
        _json_response({"error": "forbidden"}, status_code=403),
    )
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        with pytest.raises(ConfluenceError, match="403"):
            client.upload_attachment("99", img, "img.png")


# ── Orphan detection ───────────────────────────────────────────────────────────


def test_stamp_managed_posts_when_absent() -> None:
    transport = _MockTransport(
        httpx.Response(404, text="not found"),  # GET — absent
        httpx.Response(200, json={}),           # POST — create
    )
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.stamp_managed("42")
    assert transport.requests[0].method == "GET"
    assert "/properties/mk2conf-managed" in str(transport.requests[0].url)
    assert transport.requests[1].method == "POST"
    body = json.loads(transport.requests[1].content)
    assert body["key"] == "mk2conf-managed"
    assert body["value"] is True


def test_stamp_managed_skips_when_already_stamped() -> None:
    transport = _MockTransport(httpx.Response(200, json={"key": "mk2conf-managed", "value": True}))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.stamp_managed("42")
    assert len(transport.requests) == 1  # only the GET, no POST


def _desc(item_id: str, *, depth: int = 1, type_: str = "page", status: str = "current") -> dict[str, object]:
    return {"id": item_id, "title": f"T{item_id}", "type": type_, "status": status, "depth": depth}


class _RouteTransport(httpx.BaseTransport):
    """Transport that answers by URL path (and cursor), recording every request."""

    def __init__(self, routes: dict[tuple[str, str | None], httpx.Response]) -> None:
        self._routes = routes
        self.requests: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = (request.url.path, request.url.params.get("cursor"))
        if key not in self._routes:
            return httpx.Response(404, text=f"unexpected request {key}")
        return self._routes[key]


def test_get_descendant_pages_returns_current_pages() -> None:
    payload = {
        "results": [_desc("10"), _desc("11", depth=2), _desc("12", type_="whiteboard")],
        "_links": {},
    }
    transport = _MockTransport(_json_response(payload))
    with ConfluenceClient(_make_config()) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        pages = client.get_descendant_pages("99")
    assert pages == [DescendantPage("10", "T10"), DescendantPage("11", "T11")]


def test_get_descendant_pages_sends_integer_depth_when_paginating() -> None:
    """Regression for #57: depth=all is rejected by Confluence Cloud (HTTP 400)."""
    page1 = {
        "results": [_desc("10")],
        "_links": {"next": "/wiki/api/v2/pages/99/descendants?cursor=abc&depth=5"},
    }
    page2 = {"results": [_desc("11")], "_links": {}}
    transport = _MockTransport(_json_response(page1), _json_response(page2))
    with ConfluenceClient(_make_config()) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        pages = client.get_descendant_pages("99")
    assert [p.id for p in pages] == ["10", "11"]
    assert len(transport.requests) == 2
    first = transport.requests[0].url
    assert first.path == "/wiki/api/v2/pages/99/descendants"
    assert first.params["depth"] == "5"
    assert first.params["limit"] == "250"
    follow_up = transport.requests[1].url
    assert follow_up.path == "/wiki/api/v2/pages/99/descendants"
    assert follow_up.params["cursor"] == "abc"
    assert follow_up.params["depth"] == "5"


def test_get_descendant_pages_skips_archived_items() -> None:
    payload = {
        "results": [_desc("10"), _desc("11", status="archived"), _desc("12", depth=5, status="archived")],
        "_links": {},
    }
    transport = _MockTransport(_json_response(payload))
    with ConfluenceClient(_make_config()) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        pages = client.get_descendant_pages("99")
    assert [p.id for p in pages] == ["10"]
    assert len(transport.requests) == 1  # archived item at max depth is not followed


def test_get_descendant_pages_follows_pages_and_folders_past_max_depth() -> None:
    base = "/wiki/api/v2"
    transport = _RouteTransport({
        (f"{base}/pages/99/descendants", None): _json_response({
            "results": [_desc("10"), _desc("50", depth=5), _desc("60", depth=5, type_="folder")],
            "_links": {},
        }),
        (f"{base}/pages/50/descendants", None): _json_response({
            "results": [_desc("51")],
            "_links": {"next": f"{base}/pages/50/descendants?cursor=p2"},
        }),
        (f"{base}/pages/50/descendants", "p2"): _json_response({
            "results": [_desc("52")], "_links": {},
        }),
        (f"{base}/folders/60/descendants", None): _json_response({
            "results": [_desc("61"), _desc("62", depth=5)], "_links": {},
        }),
        (f"{base}/pages/62/descendants", None): _json_response({
            "results": [_desc("63")], "_links": {},
        }),
    })
    with ConfluenceClient(_make_config()) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        pages = client.get_descendant_pages("99")
    assert sorted(p.id for p in pages) == ["10", "50", "51", "52", "61", "62", "63"]
    assert all(r.url.params["depth"] == "5" for r in transport.requests)
    assert [r.url.path for r in transport.requests] == [
        f"{base}/pages/99/descendants",
        f"{base}/pages/50/descendants",
        f"{base}/pages/50/descendants",
        f"{base}/folders/60/descendants",
        f"{base}/pages/62/descendants",
    ]


def test_get_descendant_pages_raises_when_deep_query_fails() -> None:
    """A failed follow-up query must abort, never return a partial tree."""
    base = "/wiki/api/v2"
    transport = _RouteTransport({
        (f"{base}/pages/99/descendants", None): _json_response({
            "results": [_desc("10"), _desc("50", depth=5)], "_links": {},
        }),
        (f"{base}/pages/50/descendants", None): httpx.Response(403, text="forbidden"),
    })
    with ConfluenceClient(_make_config()) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        with pytest.raises(ConfluenceError, match="403"):
            client.get_descendant_pages("99")


def test_is_managed_returns_true_when_present() -> None:
    transport = _MockTransport(httpx.Response(200, json={"key": "mk2conf-managed", "value": True}))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        assert client.is_managed("42") is True


def test_is_managed_returns_false_when_absent() -> None:
    transport = _MockTransport(httpx.Response(404, text="not found"))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        assert client.is_managed("42") is False


def test_delete_page_sends_delete_request() -> None:
    transport = _MockTransport(httpx.Response(204, text=""))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.delete_page("42")
    assert transport.requests[0].method == "DELETE"
    assert "/pages/42" in str(transport.requests[0].url)
    assert "purge" not in transport.requests[0].url.params  # trash, never purge


def test_delete_page_raises_on_error() -> None:
    transport = _MockTransport(httpx.Response(403, text="forbidden"))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        with pytest.raises(ConfluenceError):
            client.delete_page("42")


# ── _http raises when not used as context manager ─────────────────────────────


def test_http_raises_when_not_context_manager() -> None:
    """Accessing _http outside a context manager must raise RuntimeError."""
    from mkdocs_to_confluence.publisher.client import ConfluenceClient
    config = _make_config()
    client = ConfluenceClient(config)
    with pytest.raises(RuntimeError, match="context manager"):
        _ = client._http


# ── get_space_id_from_page: 404 ───────────────────────────────────────────────


def test_get_space_id_from_page_raises_on_404() -> None:
    """HTTP 404 must raise ConfluenceError with a helpful message."""
    transport = _MockTransport(_json_response({"message": "Not Found"}, status_code=404))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        with pytest.raises(ConfluenceError, match="404"):
            client.get_space_id_from_page("999")


# ── update_page with parent_id ────────────────────────────────────────────────


def test_update_page_includes_parent_id_when_provided() -> None:
    """When parent_id is supplied it must appear in the request body."""
    returned_page = {"id": "99", "title": "Updated", "version": {"number": 2}}
    transport = _MockTransport(_json_response(returned_page))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.update_page("99", "Updated", "<p>new</p>", version=2, parent_id="77")
    body = json.loads(transport.requests[0].content)
    assert body["parentId"] == "77"


# ── find_folder_under ─────────────────────────────────────────────────────────


def test_find_folder_under_page_parent() -> None:
    """Uses /pages/{id}/direct-children when parent is a page."""
    payload = {"results": [{"type": "folder", "title": "Section", "id": "77"}]}
    transport = _MockTransport(_json_response(payload))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        result = client.find_folder_under("ROOT", "Section", parent_is_folder=False)
    assert result is not None
    assert result["id"] == "77"
    assert "/pages/ROOT/direct-children" in str(transport.requests[0].url)


def test_find_folder_under_folder_parent() -> None:
    """Uses /folders/{id}/direct-children when parent_is_folder=True."""
    payload = {"results": [{"type": "folder", "title": "Sub", "id": "88"}]}
    transport = _MockTransport(_json_response(payload))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        result = client.find_folder_under("FOLDERID", "Sub", parent_is_folder=True)
    assert result is not None
    assert result["id"] == "88"
    assert "/folders/FOLDERID/direct-children" in str(transport.requests[0].url)


def test_find_folder_under_returns_none_when_not_found() -> None:
    payload = {"results": [{"type": "page", "title": "Other", "id": "99"}]}
    transport = _MockTransport(_json_response(payload))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        result = client.find_folder_under("ROOT", "Missing", parent_is_folder=False)
    assert result is None


# ── resolve_inline_comment ─────────────────────────────────────────────────────


def test_resolve_inline_comment_sends_get_then_put() -> None:
    """resolve_inline_comment GETs the current comment, then PUTs with resolved=True and a version bump."""
    existing = {
        "id": "42",
        "version": {"number": 3},
        "body": {"storage": {"value": "<p>Original body</p>"}},
        "resolved": False,
    }
    transport = _MockTransport(
        _json_response(existing),  # GET → current state
        _json_response({}),        # PUT → resolved
    )
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.resolve_inline_comment("42")
    assert len(transport.requests) == 2
    get_req = transport.requests[0]
    assert get_req.method == "GET"
    assert "/inline-comments/42" in str(get_req.url)
    put_req = transport.requests[1]
    assert put_req.method == "PUT"
    body = json.loads(put_req.content)
    assert body["version"]["number"] == 4
    assert body["resolved"] is True
    assert body["body"]["value"] == "<p>Original body</p>"


# ── find_folder_in_space ──────────────────────────────────────────────────────


def test_find_folder_in_space_returns_match() -> None:
    payload = {"results": [{"title": "Section", "id": "55"}]}
    transport = _MockTransport(_json_response(payload))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        result = client.find_folder_in_space("42", "Section")
    assert result is not None
    assert result["id"] == "55"


def test_find_folder_in_space_returns_none_when_no_space_key() -> None:
    """Returns None immediately when space_key is not configured."""
    from mkdocs_to_confluence.loader.config import ConfluenceConfig
    config = ConfluenceConfig(
        base_url="https://example.atlassian.net",
        space_key=None,
        email="user@example.com",
        token="tok",
        parent_page_id="999",
    )
    with ConfluenceClient(config) as client:
        client._client = httpx.Client()  # type: ignore[assignment]
        result = client.find_folder_in_space("42", "Section")
    assert result is None


def test_find_folder_in_space_returns_none_when_no_match() -> None:
    payload = {"results": [{"title": "OtherFolder", "id": "55"}]}
    transport = _MockTransport(_json_response(payload))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        result = client.find_folder_in_space("42", "TargetFolder")
    assert result is None


# ── create_folder: 400 fallback ───────────────────────────────────────────────


def test_create_folder_returns_existing_on_400_duplicate() -> None:
    """When Confluence returns 400 'same title', falls back to find_folder_in_space."""
    bad_response = httpx.Response(
        400,
        content=b"folder exists with the same title",
        headers={"Content-Type": "text/plain"},
    )
    existing_folder_payload = {"results": [{"title": "MySection", "id": "77"}]}
    good_response = _json_response(existing_folder_payload)
    transport = _MockTransport(bad_response, good_response)
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        result = client.create_folder("42", "MySection")
    assert result["id"] == "77"


def test_create_folder_with_parent_id() -> None:
    """create_folder sends parentId in the payload when provided."""
    payload = {"id": "99", "title": "Sub", "spaceId": "42"}
    transport = _MockTransport(_json_response(payload))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        result = client.create_folder("42", "Sub", parent_id="77")
    assert result["id"] == "99"
    body = json.loads(transport.requests[0].content)
    assert body["parentId"] == "77"


# ── get_page_inline_comments ───────────────────────────────────────────────────


def test_get_page_inline_comments_returns_comments() -> None:
    payload = {
        "results": [
            {"id": "c1", "body": {"storage": {"value": "<p>Nice</p>"}}},
            {"id": "c2", "body": {"storage": {"value": "<p>Fix this</p>"}}},
        ],
        "_links": {},
    }
    transport = _MockTransport(_json_response(payload))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        comments = client.get_page_inline_comments("42")
    assert len(comments) == 2
    assert comments[0]["id"] == "c1"
    assert comments[1]["id"] == "c2"
    req = transport.requests[0]
    assert "/pages/42/inline-comments" in str(req.url)
    assert "resolution-status=open" in str(req.url)


def test_get_page_inline_comments_paginates() -> None:
    page1 = {
        "results": [{"id": "c1"}],
        "_links": {"next": "/wiki/api/v2/pages/42/inline-comments?cursor=abc"},
    }
    page2 = {
        "results": [{"id": "c2"}],
        "_links": {},
    }
    transport = _MockTransport(_json_response(page1), _json_response(page2))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        comments = client.get_page_inline_comments("42")
    assert len(comments) == 2
    assert len(transport.requests) == 2


# ── get_page_footer_comments ───────────────────────────────────────────────────


def test_get_page_footer_comments_returns_comments() -> None:
    payload = {
        "results": [{"id": "f1", "body": {"storage": {"value": "<p>Footer note</p>"}}}],
        "_links": {},
    }
    transport = _MockTransport(_json_response(payload))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        comments = client.get_page_footer_comments("42")
    assert len(comments) == 1
    assert comments[0]["id"] == "f1"
    req = transport.requests[0]
    assert "/pages/42/footer-comments" in str(req.url)


def test_get_page_footer_comments_paginates() -> None:
    page1 = {
        "results": [{"id": "f1"}],
        "_links": {"next": "/wiki/api/v2/pages/42/footer-comments?cursor=xyz"},
    }
    page2 = {
        "results": [{"id": "f2"}],
        "_links": {},
    }
    transport = _MockTransport(_json_response(page1), _json_response(page2))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        comments = client.get_page_footer_comments("42")
    assert len(comments) == 2
    assert len(transport.requests) == 2


# ── add_comment_reply ──────────────────────────────────────────────────────────


def test_add_comment_reply_posts_reply() -> None:
    transport = _MockTransport(_json_response({"id": "reply-1"}))
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.add_comment_reply("42", "Thanks, fixed!")
    req = transport.requests[0]
    assert req.method == "POST"
    assert "/content/42/child/comment" in str(req.url)
    body = json.loads(req.content)
    assert body["type"] == "comment"
    assert "<p>Thanks, fixed!</p>" in body["body"]["storage"]["value"]


# ── resolve_footer_comment ─────────────────────────────────────────────────────


def test_resolve_footer_comment_sends_get_then_put() -> None:
    existing = {
        "id": "99",
        "version": {"number": 2},
        "body": {"storage": {"value": "<p>Old footer</p>"}},
        "resolved": False,
    }
    transport = _MockTransport(
        _json_response(existing),  # GET
        _json_response({}),        # PUT
    )
    config = _make_config()
    with ConfluenceClient(config) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        client.resolve_footer_comment("99")
    assert len(transport.requests) == 2
    get_req = transport.requests[0]
    assert "/footer-comments/99" in str(get_req.url)
    put_req = transport.requests[1]
    assert put_req.method == "PUT"
    body = json.loads(put_req.content)
    assert body["version"]["number"] == 3
    assert body["resolved"] is True
    assert body["body"]["value"] == "<p>Old footer</p>"


# ── _request retry logic ──────────────────────────────────────────────────────

def _rate_limit_response(retry_after: str | None = None) -> httpx.Response:
    headers = {"Content-Type": "application/json"}
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return httpx.Response(429, content=b'{"message":"rate limited"}', headers=headers)


def test_request_retries_on_429_then_succeeds(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("time.sleep", lambda _: None)
    transport = _MockTransport(
        _rate_limit_response(),     # attempt 0 → 429
        _json_response({"id": "1"}),  # attempt 1 → 200
    )
    with httpx.Client(transport=transport) as http:
        resp = http_request_with_retry(
            lambda: http.get("https://example.atlassian.net/wiki/api/v2/test"), "test_op"
        )
    assert resp.status_code == 200
    assert len(transport.requests) == 2
    out = capsys.readouterr().out
    assert "rate-limited" in out
    assert "attempt 1/3" in out


def test_request_respects_retry_after_header(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("time.sleep", lambda s: sleeps.append(s))
    transport = _MockTransport(
        _rate_limit_response(retry_after="5"),
        _json_response({}),
    )
    with httpx.Client(transport=transport) as http:
        http_request_with_retry(
            lambda: http.get("https://example.atlassian.net/wiki/api/v2/test"), "test_op"
        )
    assert sleeps == [5.0]


def test_request_caps_retry_after(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("time.sleep", lambda s: sleeps.append(s))
    transport = _MockTransport(
        _rate_limit_response(retry_after="9999"),  # absurd value
        _json_response({}),
    )
    with httpx.Client(transport=transport) as http:
        http_request_with_retry(
            lambda: http.get("https://example.atlassian.net/wiki/api/v2/test"), "test_op"
        )
    assert sleeps == [60.0]


def test_request_uses_backoff_without_retry_after(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("time.sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr("random.uniform", lambda _a, _b: 0.0)
    transport = _MockTransport(
        _rate_limit_response(),  # no Retry-After
        _json_response({}),
    )
    with httpx.Client(transport=transport) as http:
        http_request_with_retry(
            lambda: http.get("https://example.atlassian.net/wiki/api/v2/test"), "test_op"
        )
    assert len(sleeps) == 1
    assert sleeps[0] == 1.0  # 2^0 + 0.0 jitter


def test_request_raises_after_max_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.sleep", lambda _: None)
    transport = _MockTransport(
        _rate_limit_response(),
        _rate_limit_response(),
        _rate_limit_response(),
        _rate_limit_response(),  # 4 total = 1 + 3 retries
    )
    with httpx.Client(transport=transport) as http:
        with pytest.raises(ConfluenceError, match="rate-limited after 3 retries"):
            http_request_with_retry(
                lambda: http.get("https://example.atlassian.net/wiki/api/v2/test"), "test_op"
            )
    assert len(transport.requests) == 4


def test_request_prints_warning_each_retry(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("time.sleep", lambda _: None)
    transport = _MockTransport(
        _rate_limit_response(),
        _rate_limit_response(),
        _json_response({}),
    )
    with httpx.Client(transport=transport) as http:
        http_request_with_retry(
            lambda: http.get("https://example.atlassian.net/wiki/api/v2/test"), "my_op"
        )
    out = capsys.readouterr().out
    assert out.count("rate-limited") == 2
    assert "attempt 1/3" in out
    assert "attempt 2/3" in out


def test_request_clamps_negative_retry_after(monkeypatch: pytest.MonkeyPatch) -> None:
    # time.sleep raises ValueError on negative values.
    sleeps: list[float] = []
    monkeypatch.setattr("time.sleep", lambda s: sleeps.append(s))
    transport = _MockTransport(
        _rate_limit_response(retry_after="-5"),
        _json_response({}),
    )
    with httpx.Client(transport=transport) as http:
        http_request_with_retry(
            lambda: http.get("https://example.atlassian.net/wiki/api/v2/test"), "test_op"
        )
    assert sleeps == [0.0]


def test_client_get_retries_on_429(monkeypatch: pytest.MonkeyPatch) -> None:
    # Reads are rate-limited too; a 429 on a lookup must not abort the publish.
    monkeypatch.setattr("time.sleep", lambda _: None)
    transport = _MockTransport(
        _rate_limit_response(),
        _json_response({"results": [{"id": "7", "title": "Home"}]}),
    )
    with ConfluenceClient(_make_config()) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        page = client.find_page("42", "Home")
    assert page == {"id": "7", "title": "Home"}
    assert len(transport.requests) == 2


def test_client_paginated_get_retries_on_429(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.sleep", lambda _: None)
    transport = _MockTransport(
        _json_response({
            "results": [_desc("1")],
            "_links": {"next": "/wiki/api/v2/pages/9/descendants?cursor=abc"},
        }),
        _rate_limit_response(),
        _json_response({"results": [_desc("2")], "_links": {}}),
    )
    with ConfluenceClient(_make_config()) as client:
        client._client = httpx.Client(transport=transport)  # type: ignore[assignment]
        pages = client.get_descendant_pages("9")
    assert [p.id for p in pages] == ["1", "2"]
    assert transport.requests[2].url.params["cursor"] == "abc"
