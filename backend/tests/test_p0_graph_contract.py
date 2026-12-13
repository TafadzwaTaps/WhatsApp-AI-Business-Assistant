"""P0 Graph upgrade: exact URL/payload shapes on the default version, two-step media download, and
status-webhook parsing with the v24.0+ shape (no `conversation` object). All HTTP mocked; nothing reaches Meta.
Interactive replies, shared/dedicated numbers, opt-out, handoff, order notifications and scheduled
campaigns are covered by the existing suites."""
import asyncio

import pytest

BASE = "https://graph.facebook.com/v25.0"


class _Resp:
    status_code = 200

    def __init__(self, body=None, content=b""):
        self._b, self.content = body or {}, content

    def json(self):
        return self._b

    def raise_for_status(self):
        pass


@pytest.fixture(autouse=True)
def _default_version(monkeypatch):
    monkeypatch.delenv("WA_GRAPH_VERSION", raising=False)


@pytest.fixture
def posts(monkeypatch):
    import requests
    calls = []

    def post(url, *a, **k):
        calls.append((url, k))
        return _Resp({"id": "MEDIA1", "messages": [{"id": "wamid.1"}]})
    monkeypatch.setattr(requests, "post", post)
    return calls


def test_image_message_shape(posts):
    from services import whatsapp_catalog as cat
    cat.send_product_image("PID", "T", "whatsapp:263771000111",
                           {"name": "Burger", "price": 5, "image_url": "https://cdn.example/b.png"})
    url, k = posts[0]
    body = k["json"]
    assert url == f"{BASE}/PID/messages"
    assert set(body) == {"messaging_product", "to", "type", "image"}
    assert body["messaging_product"] == "whatsapp" and body["to"] == "263771000111" and body["type"] == "image"
    assert set(body["image"]) == {"link", "caption"} and body["image"]["link"] == "https://cdn.example/b.png"


def test_document_upload_and_message_shape(posts, tmp_path):
    from integrations import whatsapp as wa
    f = tmp_path / "invoice.pdf"
    f.write_bytes(b"%PDF-1.4")
    wa.send_whatsapp_document("263771000111", str(f), "T", "PID", "Invoice")
    (up_url, up), (send_url, send) = posts
    assert up_url == f"{BASE}/PID/media" and up["files"]["messaging_product"] == (None, "whatsapp")
    assert up["files"]["file"][2] == "application/pdf"
    assert send_url == f"{BASE}/PID/messages"
    assert send["json"]["type"] == "document" and send["json"]["document"]["id"] == "MEDIA1"
    assert send["json"]["document"]["caption"] == "Invoice"


def test_template_payload_shape():
    from services import wa_templates as wt
    body = wt.build_payload("263771000111", {"name": "n_1", "language": "en", "param_spec": []}, {})
    assert body["messaging_product"] == "whatsapp" and body["type"] == "template"
    assert body["template"]["name"] == "n_1" and body["template"]["language"] == {"code": "en"}


@pytest.mark.parametrize("kind,mime", [("voice", "audio/ogg"), ("image", "image/png")])
def test_media_download_is_two_step_with_bearer_token(monkeypatch, kind, mime):
    import httpx
    from services import whatsapp_service as ws
    gets, uploads = [], []
    cdn = "https://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=1"

    class Client:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def get(self, url, **k):
            gets.append((url, k["headers"]["Authorization"]))
            if url.startswith("https://graph.facebook.com/"):
                return _Resp({"url": cdn, "mime_type": mime, "file_size": 4})
            return _Resp(content=b"data")

        async def post(self, url, **k):
            uploads.append(k["files"]["file"][1])
            return _Resp({"text": "two burgers"})

    async def ok(url): return True
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    monkeypatch.setattr(ws, "_media_url_ok", ok)
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    if kind == "voice":
        assert asyncio.run(ws.transcribe_whatsapp_voice_note("M9", "T")) == "two burgers"
        assert uploads == [b"data"]
    else:
        assert asyncio.run(ws.download_whatsapp_media("M9", "T")) == (b"data", "image/png")
    assert gets == [(f"{BASE}/M9", "Bearer T"), (cdn, "Bearer T")]


def test_status_webhooks_parse_without_conversation_object(monkeypatch):
    import crud.messages
    import routes.webhook_routes as wh
    seen = []
    monkeypatch.setattr(crud.messages, "apply_delivery_status", lambda *a: seen.append(a))
    statuses = [
        {"id": "w1", "status": "sent", "pricing": {"category": "utility"}},
        {"id": "w2", "status": "delivered"},
        {"id": "w3", "status": "read", "conversation": {"id": "c"}},
        {"id": "w4", "status": "failed", "errors": [{"code": 131047, "title": "Re-engagement message"}]},
    ]
    wh._apply_status_events({"entry": [{"changes": [{"value": {"statuses": statuses}}]}]})
    assert seen == [("w1", "sent", None), ("w2", "delivered", None), ("w3", "read", None),
                    ("w4", "failed", "131047: Re-engagement message")]
