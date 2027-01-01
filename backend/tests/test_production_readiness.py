import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


def test_fastembed_model_is_supported_at_expected_dimension():
    from fastembed import TextEmbedding

    model = next(
        item for item in TextEmbedding.list_supported_models()
        if item["model"] == "sentence-transformers/all-MiniLM-L6-v2"
    )
    assert model["dim"] == 384


def test_qdrant_dimension_mismatch_does_not_delete_collection(monkeypatch):
    from app.rag import vector_store

    client = MagicMock()
    client.get_collections.return_value.collections = [SimpleNamespace(name="documents")]
    client.get_collection.return_value.config.params.vectors.size = 768
    monkeypatch.setattr(
        vector_store,
        "get_settings",
        lambda: SimpleNamespace(QDRANT_API_KEY=""),
    )
    monkeypatch.setattr(vector_store, "QdrantClient", lambda **_: client)

    with pytest.raises(ValueError, match="collection was not modified"):
        vector_store.VectorStore("https://qdrant.example", "documents", 384)

    client.delete_collection.assert_not_called()


def test_upload_middleware_rejects_oversized_chunked_request():
    from app.core.upload_limits import UploadSizeLimitMiddleware

    received_messages = iter([
        {"type": "http.request", "body": b"1234", "more_body": True},
    ])
    sent_messages = []

    async def app(scope, receive, send):
        await receive()

    async def receive():
        return next(received_messages)

    async def send(message):
        sent_messages.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/documents/upload",
        "headers": [],
    }

    asyncio.run(UploadSizeLimitMiddleware(app, max_request_bytes=3)(scope, receive, send))
    assert sent_messages[0]["status"] == 413


def test_upload_middleware_forwards_each_body_chunk_and_more_body_flag():
    from app.core.upload_limits import UploadSizeLimitMiddleware

    incoming_messages = iter([
        {"type": "http.request", "body": b"first ", "more_body": True},
        {"type": "http.request", "body": b"second", "more_body": False},
    ])
    received_messages = []
    sent_messages = []

    async def app(scope, receive, send):
        while True:
            message = await receive()
            received_messages.append(message)
            if not message.get("more_body", False):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def receive():
        return next(incoming_messages)

    async def send(message):
        sent_messages.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/documents/upload",
        "headers": [],
    }

    asyncio.run(UploadSizeLimitMiddleware(app, max_request_bytes=20)(scope, receive, send))

    assert [message["body"] for message in received_messages] == [b"first ", b"second"]
    assert [message["more_body"] for message in received_messages] == [True, False]
    assert sent_messages[0]["status"] == 200
