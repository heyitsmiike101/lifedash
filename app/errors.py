"""One place that decides what `code` rides alongside `detail` on an
`/api/v1` error body.

Every error out of this API is `{"detail": "a human sentence"}` -- that part
was already true everywhere (every route raises `HTTPException(status,
"...")` with a plain string). What was missing is the `code` an agent can
branch on without string-matching the sentence: `api_key_required`,
`scope_missing`, `not_found`, `conflict`, `validation`. Bolting `code` onto
the response here, keyed off the status an endpoint already raises, means
every existing `raise HTTPException(404, "note not found")` gets a `code`
for free -- no need to touch fifty call sites or invent a parallel
exception hierarchy just to carry one extra field.
"""

from __future__ import annotations

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

# Status -> code, for anything under /api/v1. A status this table doesn't
# name (e.g. a plain 200-range response, or a 500 nobody meant to raise on
# purpose) simply gets no "code" key -- better an agent sees {"detail": ...}
# with nothing to branch on than a code that lies about what happened.
_CODE_BY_STATUS: dict[int, str] = {
    401: "api_key_required",
    403: "scope_missing",
    404: "not_found",
    409: "conflict",
    413: "validation",
    422: "validation",
}


def _is_api(request: Request) -> bool:
    return request.url.path.startswith("/api/v1")


async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    body: dict = {"detail": exc.detail}
    if _is_api(request):
        code = _CODE_BY_STATUS.get(exc.status_code)
        if code:
            body["code"] = code
    return JSONResponse(status_code=exc.status_code, content=body, headers=exc.headers)


async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    # FastAPI's default 422 body is {"detail": [{"loc": ..., "msg": ...}, ...]}
    # -- a list, not the human sentence every other error on this API is. An
    # agent that already branches on `detail` being a string for every other
    # 4xx would have to special-case pydantic validation alone; folding it
    # into the same {"detail": "<sentence>", "code": "validation"} shape means
    # there is exactly one error shape to learn. Left as the framework
    # default outside /api/v1 -- the HTML routes' own forms don't parse this
    # body as JSON, and changing it there is out of this slice's scope.
    if not _is_api(request):
        return JSONResponse(status_code=422, content=jsonable_encoder({"detail": exc.errors()}))

    errors = exc.errors()
    if errors:
        first = errors[0]
        loc = ".".join(str(p) for p in first.get("loc", []) if p != "body")
        sentence = f"{loc}: {first.get('msg')}" if loc else str(first.get("msg"))
    else:  # pragma: no cover - FastAPI never raises this with an empty list
        sentence = "request body failed validation"
    body: dict = {"detail": sentence}
    if _is_api(request):
        body["code"] = "validation"
    return JSONResponse(status_code=422, content=body)
