"""Safe error responses: no stack traces or internals, always a request ID (SEC §9)."""

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.modules.access.authz import PermissionDenied

log = logging.getLogger("datacore.errors")


def _body(code: str, message: str, request: Request) -> dict[str, object]:
    rid = request.scope.get("state", {}).get("request_id")
    return {"error": {"code": code, "message": message, "request_id": rid}}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {
            401: "unauthenticated",
            403: "forbidden",
            404: "not_found",
            405: "method_not_allowed",
            429: "rate_limited",
            502: "upstream_error",
            503: "unavailable",
            504: "upstream_timeout",
        }.get(exc.status_code, "http_error")
        # 502/504 carry adapter messages that are already scrubbed of secrets.
        safe = exc.status_code < 500 or exc.status_code in (502, 503, 504)
        message = exc.detail if isinstance(exc.detail, str) and safe else "Error."
        if isinstance(exc.detail, dict) and safe:  # {"code", "message"} from our own code
            code = str(exc.detail.get("code", code))
            message = str(exc.detail.get("message", message))
        return JSONResponse(_body(code, message, request), status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Field locations and types only; never echo submitted values.
        fields = [{"loc": list(e.get("loc", [])), "type": e.get("type")} for e in exc.errors()]
        body = _body("validation_error", "Invalid request.", request)
        body["error"]["fields"] = fields  # type: ignore[index]
        return JSONResponse(body, status_code=422)

    @app.exception_handler(PermissionDenied)
    async def denied(request: Request, exc: PermissionDenied) -> JSONResponse:
        # Same message regardless of whether the resource exists (anti-enumeration).
        return JSONResponse(_body("forbidden", "Not permitted.", request), status_code=403)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled_error", extra={"path": request.url.path})
        return JSONResponse(_body("internal_error", "Internal error.", request), status_code=500)
