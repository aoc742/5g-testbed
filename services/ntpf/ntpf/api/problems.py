"""3GPP TS 29.571 §5.2.7 ProblemDetails (RFC 7807) error handling & SBA headers."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field


class InvalidParam(BaseModel):
    param: str = Field(..., description="JSON Pointer or query parameter name")
    reason: str = Field(..., description="Human-readable validation failure reason")


class ProblemDetails(BaseModel):
    """3GPP TS 29.571 Table 5.2.7.1-1 ProblemDetails (application/problem+json)."""

    type: str = Field(
        "about:blank",
        description="URI reference identifying the problem type",
    )
    title: str = Field(..., description="Short human-readable summary of the problem")
    status: int = Field(..., description="HTTP status code")
    detail: str | None = Field(None, description="Specific explanation for this occurrence")
    instance: str | None = Field(None, description="URI of the request that caused the error")
    cause: str | None = Field(
        None,
        description="Machine-readable 3GPP application error cause (e.g. CONTEXT_NOT_FOUND)",
    )
    invalidParams: list[InvalidParam] | None = Field(
        None,
        description="List of invalid parameters for 400/422 validation errors",
    )
    supportedFeatures: str | None = None


_STATUS_TO_CAUSE: dict[int, tuple[str, str]] = {
    400: ("INVALID_MSG_FORMAT", "Bad Request"),
    401: ("UNAUTHORIZED", "Unauthorized"),
    403: ("FORBIDDEN", "Forbidden"),
    404: ("CONTEXT_NOT_FOUND", "Resource Not Found"),
    409: ("CONFLICT", "Conflict"),
    422: ("MANDATORY_IE_INCORRECT", "Unprocessable Entity"),
    500: ("SYSTEM_FAILURE", "Internal Server Error"),
    503: ("SERVICE_UNAVAILABLE", "Service Unavailable"),
}


def register_3gpp_error_handlers(app: FastAPI) -> None:
    """Register 3GPP TS 29.571 ProblemDetails exception handlers and SBI headers."""

    @app.middleware("http")
    async def add_3gpp_sbi_headers(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        response.headers.setdefault(
            "3gpp-Sbi-Sender-Timestamp",
            datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT"),
        )
        if hasattr(request.app.state, "store"):
            response.headers.setdefault(
                "X-NTPF-Revision", str(request.app.state.store.revision)
            )
        return response

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        cause, title = _STATUS_TO_CAUSE.get(exc.status_code, ("UNSPECIFIED", "Error"))
        problem = ProblemDetails(
            type=f"urn:3gpp:ntpf:problem:{cause.lower().replace('_', '-')}",
            title=title,
            status=exc.status_code,
            detail=str(exc.detail),
            instance=str(request.url.path),
            cause=cause,
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=problem.model_dump(exclude_none=True),
            media_type="application/problem+json",
            headers=exc.headers or None,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        invalid_params = []
        for err in exc.errors():
            loc = "/".join(str(p) for p in err.get("loc", ()))
            invalid_params.append(
                InvalidParam(param=f"/{loc}" if loc else "/", reason=str(err.get("msg", "invalid")))
            )
        problem = ProblemDetails(
            type="urn:3gpp:ntpf:problem:mandatory-ie-incorrect",
            title="Validation Error",
            status=422,
            detail="One or more request parameters failed schema validation.",
            instance=str(request.url.path),
            cause="MANDATORY_IE_INCORRECT",
            invalidParams=invalid_params,
        )
        return JSONResponse(
            status_code=422,
            content=problem.model_dump(exclude_none=True),
            media_type="application/problem+json",
        )
