from time import perf_counter

from starlette.responses import JSONResponse

from app.core.logging import get_logger

logger = get_logger("upload_middleware")


class UploadTooLarge(Exception):
    pass


class UploadSizeLimitMiddleware:
    def __init__(self, app, max_request_bytes: int):
        self.app = app
        self.max_request_bytes = max_request_bytes

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] != "http"
            or scope.get("method") != "POST"
            or scope.get("path") != "/api/documents/upload"
        ):
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        content_length = headers.get(b"content-length")
        try:
            request_content_length = int(content_length) if content_length else None
        except ValueError:
            request_content_length = None

        started_at = perf_counter()
        scope.setdefault("state", {})["upload_started_at"] = started_at
        logger.info(
            "upload_request_received",
            request_content_length_bytes=request_content_length,
            content_type=headers.get(b"content-type", b"").split(b";", 1)[0].decode(
                "ascii", errors="ignore"
            ),
        )

        response_status = None

        async def observed_send(message):
            nonlocal response_status
            if message["type"] == "http.response.start":
                response_status = message["status"]
            await send(message)

        if content_length:
            try:
                if int(content_length) > self.max_request_bytes:
                    await self._respond_too_large(scope, receive, observed_send)
                    logger.warning(
                        "upload_request_rejected",
                        status_code=413,
                        request_content_length_bytes=request_content_length,
                        elapsed_ms=round((perf_counter() - started_at) * 1000, 1),
                    )
                    return
            except ValueError:
                pass

        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_request_bytes:
                    raise UploadTooLarge
            return message

        try:
            await self.app(scope, limited_receive, observed_send)
        except UploadTooLarge:
            logger.warning(
                "upload_request_rejected",
                status_code=413,
                received_bytes=received,
                elapsed_ms=round((perf_counter() - started_at) * 1000, 1),
            )
            await self._respond_too_large(scope, receive, observed_send)
        except Exception as error:
            logger.error(
                "upload_request_failed",
                error_type=type(error).__name__,
                elapsed_ms=round((perf_counter() - started_at) * 1000, 1),
            )
            raise
        else:
            logger.info(
                "upload_request_completed",
                status_code=response_status,
                received_bytes=received,
                elapsed_ms=round((perf_counter() - started_at) * 1000, 1),
            )

    async def _respond_too_large(self, scope, receive, send):
        response = JSONResponse(
            status_code=413,
            content={"detail": "Upload request exceeds the configured size limit."},
        )
        await response(scope, receive, send)
