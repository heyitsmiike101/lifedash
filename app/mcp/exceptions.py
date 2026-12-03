"""Non-auth tool errors -- a note/post/project id that doesn't exist, a body
that fails a service-level check, and so on. `app/mcp/auth.py::ToolAuthError`
covers 401/403; this covers the rest of `app/errors.py`'s status->code table,
so a tool answers with the exact same `{"detail", "code"}` shape a REST
`HTTPException` would, off the SAME codes table, whichever transport a
client happens to be using.
"""

from __future__ import annotations

import json

from mcp.server.mcpserver.exceptions import ToolError

from app.errors import _CODE_BY_STATUS


class ToolCallError(ToolError):
    """Base for a tool failure that maps to a REST status this app already
    has a code for (see `app/errors.py::_CODE_BY_STATUS`). Raise a subclass
    below rather than this directly."""

    def __init__(self, status_code: int, detail: str, **extra: str) -> None:
        code = _CODE_BY_STATUS.get(status_code)
        self.status_code = status_code
        self.code = code
        self.detail = detail
        body = {"detail": detail, "code": code} if code else {"detail": detail}
        body.update(extra)
        super().__init__(json.dumps(body))


class NotFoundError(ToolCallError):
    def __init__(self, detail: str = "not found") -> None:
        super().__init__(404, detail)


class ConflictError(ToolCallError):
    def __init__(self, detail: str, **extra: str) -> None:
        super().__init__(409, detail, **extra)


class ValidationToolError(ToolCallError):
    def __init__(self, detail: str) -> None:
        super().__init__(422, detail)
