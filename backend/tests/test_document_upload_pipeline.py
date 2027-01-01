from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient


class FakeDatabase:
    def __init__(self):
        self.added = None

    async def get(self, model, _key):
        from app.database.models import Company

        if model is Company:
            return SimpleNamespace(created_by=9)
        return None

    def add(self, instance):
        self.added = instance

    async def commit(self):
        pass

    async def refresh(self, instance):
        instance.id = 42

    async def rollback(self):
        pass


class FakeStorage:
    def __init__(self):
        self.uploads = []
        self.fail_upload = False

    async def save_upload(self, upload, key):
        content = await upload.read()
        self.uploads.append((key, content))
        if self.fail_upload:
            raise HTTPException(
                status_code=502,
                detail="Document storage service is unavailable.",
            )
        return key


@pytest.fixture
def upload_context(monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:3000")
    from app.core.config import settings
    from app.core.security import get_current_user
    from app.database.database import get_db
    from app.main import app
    from app.services import document_service

    database = FakeDatabase()
    storage = FakeStorage()

    async def override_get_db():
        yield database

    async def override_current_user():
        return SimpleNamespace(id=9)

    async def ignore_background_processing(*_args):
        return None

    app.dependency_overrides.clear()
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_current_user
    monkeypatch.setattr(document_service, "get_document_storage", lambda: storage)
    monkeypatch.setattr(document_service, "process_document", ignore_background_processing)

    yield SimpleNamespace(
        app=app,
        database=database,
        settings=settings,
        storage=storage,
    )

    app.dependency_overrides.clear()


def create_client(upload_context, client_ip):
    return TestClient(
        upload_context.app,
        raise_server_exceptions=False,
        client=(client_ip, 50000),
    )


def post_upload(client, payload, filename="annual-report.pdf", content_type="application/pdf"):
    return client.post(
        "/api/documents/upload",
        data={
            "company_id": "23",
            "document_type": "Annual Report",
            "filing_date": "2025-09-20",
            "title": "Annual Report",
        },
        files={"file": (filename, payload, content_type)},
    )


def test_full_middleware_stack_accepts_small_pdf_and_cors_preflight(upload_context):
    fixture_path = Path(__file__).resolve().parents[1] / "test_nvidia_report.pdf"
    pdf_content = fixture_path.read_bytes()
    origin = "http://localhost:3000"
    client = create_client(upload_context, "198.51.100.31")

    try:
        preflight = client.options(
            "/api/documents/upload",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )
        response = client.post(
            "/api/documents/upload",
            data={
                "company_id": "23",
                "document_type": "Annual Report",
                "filing_date": "2025-09-20",
                "title": "Annual Report",
            },
            files={
                "file": (
                    "annual-report.pdf",
                    pdf_content,
                    "application/pdf",
                )
            },
            headers={
                "Origin": origin,
                "Authorization": "Bearer test-session-token",
            },
        )
    finally:
        client.close()

    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == origin
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin
    assert response.headers.get("x-request-id")
    assert upload_context.storage.uploads[0][1] == pdf_content
    assert upload_context.database.added.company_id == 23
    assert upload_context.database.added.document_type == "Annual Report"


def test_full_middleware_stack_accepts_a_1_77mb_pdf(upload_context):
    fixture_path = Path(__file__).resolve().parents[1] / "test_nvidia_report.pdf"
    pdf_content = fixture_path.read_bytes()
    target_size = 1_770_000
    large_pdf = pdf_content + b"\n%" + b"x" * (target_size - len(pdf_content) - 2)
    import pymupdf

    with pymupdf.open(stream=large_pdf, filetype="pdf") as parsed_pdf:
        assert parsed_pdf.page_count > 0

    client = create_client(upload_context, "198.51.100.32")

    try:
        response = post_upload(client, large_pdf)
    finally:
        client.close()

    assert len(large_pdf) == target_size
    assert response.status_code == 200
    assert len(upload_context.storage.uploads[0][1]) == target_size
    assert upload_context.storage.uploads[0][1] == large_pdf


def test_invalid_extension_returns_400_before_storage(upload_context):
    client = create_client(upload_context, "198.51.100.33")

    try:
        response = post_upload(client, b"not a supported document", "report.exe")
    finally:
        client.close()

    assert response.status_code == 400
    assert upload_context.storage.uploads == []


def test_oversized_request_returns_413_from_full_middleware_stack(upload_context):
    limit = (
        upload_context.settings.MAX_FILE_SIZE_MB * 1024 * 1024
        + 128 * 1024
    )
    payload = b"%PDF-1.7\n" + b"x" * limit
    client = create_client(upload_context, "198.51.100.34")

    try:
        response = post_upload(client, payload)
    finally:
        client.close()

    assert response.status_code == 413
    assert upload_context.storage.uploads == []


def test_storage_failure_returns_a_finite_502_response(upload_context):
    upload_context.storage.fail_upload = True
    client = create_client(upload_context, "198.51.100.35")

    try:
        response = post_upload(client, b"%PDF-1.7")
    finally:
        client.close()

    assert response.status_code == 502
    assert response.json()["detail"] == "Document storage service is unavailable."
