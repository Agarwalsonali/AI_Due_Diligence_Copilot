from io import BytesIO
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi import HTTPException, UploadFile
from starlette.datastructures import Headers


@pytest.fixture
def storage_module(monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:3000")
    from app.services import storage

    monkeypatch.setattr(storage.settings, "SUPABASE_URL", "https://storage.example.test")
    monkeypatch.setattr(storage.settings, "SUPABASE_STORAGE_BUCKET", "documents")
    monkeypatch.setattr(storage.settings, "SUPABASE_SERVICE_ROLE_KEY", "sb_secret_test")
    monkeypatch.setattr(storage.settings, "STORAGE_BACKEND", "supabase")
    return storage


@pytest.fixture
def mock_storage_api(monkeypatch, storage_module):
    captured_requests = []
    responses = []
    real_async_client = storage_module.httpx.AsyncClient

    async def handler(request):
        body = await request.aread()
        captured_requests.append((request, body))
        if responses:
            return responses.pop(0)
        return httpx.Response(200)

    def create_client(*args, **kwargs):
        return real_async_client(
            *args,
            transport=httpx.MockTransport(handler),
            **kwargs,
        )

    monkeypatch.setattr(storage_module.httpx, "AsyncClient", create_client)
    return captured_requests, responses


@pytest.mark.parametrize(
    ("key", "expects_authorization"),
    [
        (
            "eyJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoic2VydmljZV9yb2xlIn0.signature",
            True,
        ),
        ("sb_secret_test", False),
    ],
)
def test_headers_match_supabase_key_type(
    storage_module,
    monkeypatch,
    key,
    expects_authorization,
):
    monkeypatch.setattr(storage_module.settings, "SUPABASE_SERVICE_ROLE_KEY", key)

    headers = storage_module.DocumentStorage()._headers()

    assert headers["apikey"] == key
    assert ("Authorization" in headers) is expects_authorization
    if expects_authorization:
        assert headers["Authorization"] == f"Bearer {key}"


@pytest.mark.asyncio
async def test_upload_posts_raw_pdf_with_pdf_content_type(
    storage_module,
    mock_storage_api,
):
    captured_requests, _ = mock_storage_api
    pdf_content = b"%PDF-1.7 annual report"
    upload = UploadFile(
        file=BytesIO(pdf_content),
        filename="annual-report.pdf",
        headers=Headers({"content-type": "application/octet-stream"}),
    )

    result = await storage_module.DocumentStorage().save_upload(
        upload,
        "23/annual-report.pdf",
    )

    request, body = captured_requests[0]
    assert result == "23/annual-report.pdf"
    assert request.method == "POST"
    assert request.url.path == "/storage/v1/object/documents/23/annual-report.pdf"
    assert request.headers["apikey"] == "sb_secret_test"
    assert "authorization" not in request.headers
    assert request.headers["content-type"] == "application/pdf"
    assert "multipart/form-data" not in request.headers["content-type"]
    assert int(request.headers["content-length"]) == len(pdf_content)
    assert body == pdf_content


@pytest.mark.asyncio
async def test_upload_logs_status_and_redacts_credentials_from_error_body(
    storage_module,
    mock_storage_api,
    monkeypatch,
):
    captured_requests, responses = mock_storage_api
    responses.append(httpx.Response(
        400,
        json={
            "message": (
                "Invalid key sb_secret_test and "
                "Bearer eyJhbGci.eyJyb2xl.signature"
            )
        },
    ))
    log_error = MagicMock()
    monkeypatch.setattr(storage_module.logger, "error", log_error)
    upload = UploadFile(
        file=BytesIO(b"%PDF-1.7"),
        filename="report.pdf",
        headers=Headers({"content-type": "application/pdf"}),
    )

    with pytest.raises(HTTPException) as error:
        await storage_module.DocumentStorage().save_upload(upload, "23/report.pdf")

    assert error.value.status_code == 502
    assert captured_requests
    event, fields = log_error.call_args.args[0], log_error.call_args.kwargs
    assert event == "supabase_upload_failed"
    assert fields["status_code"] == 400
    assert "Invalid key" in fields["response_body"]
    assert "sb_secret_test" not in fields["response_body"]
    assert "eyJhbGci" not in fields["response_body"]


@pytest.mark.asyncio
async def test_download_uses_authenticated_object_endpoint_and_writes_file(
    storage_module,
    mock_storage_api,
):
    captured_requests, responses = mock_storage_api
    responses.append(httpx.Response(200, content=b"stored document"))
    storage = storage_module.DocumentStorage()

    async with storage.local_file("23/report.pdf") as local_path:
        with open(local_path, "rb") as downloaded:
            assert downloaded.read() == b"stored document"

    request, _ = captured_requests[0]
    assert request.method == "GET"
    assert request.url.path == (
        "/storage/v1/object/authenticated/documents/23/report.pdf"
    )
    assert request.headers["apikey"] == "sb_secret_test"
    assert "authorization" not in request.headers


@pytest.mark.asyncio
async def test_delete_uses_storage_prefixes_api(
    storage_module,
    mock_storage_api,
):
    captured_requests, _ = mock_storage_api

    await storage_module.DocumentStorage().delete("23/report.pdf")

    request, body = captured_requests[0]
    assert request.method == "DELETE"
    assert request.url.path == "/storage/v1/object/documents"
    assert request.headers["apikey"] == "sb_secret_test"
    assert "authorization" not in request.headers
    assert b'"prefixes":["23/report.pdf"]' in body
