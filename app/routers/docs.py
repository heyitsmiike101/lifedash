"""API documentation, in three shapes. Canonical URL is /api-docs (HTML);
/api-docs.md serves the identical prose as plain markdown for an agent that
wants to read it without parsing HTML; /llms.txt is a separate, denser
reference built for an agent to skim (see docs_content.py -- both are
generated from the same ROUTE_TABLE so they can't drift on which endpoints
exist, even though their prose differs).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from app.db import get_session
from app.services.docs_content import API_DOCS_MARKDOWN, LLMS_TXT, markdown_to_html
from app.templating import templates

router = APIRouter(tags=["docs"])


@router.get("/api-docs")
def api_docs_html(request: Request, session: Session = Depends(get_session)):
    # Reuses ui.py's sidebar context so this page keeps the same site chrome
    # as everything else, rather than being a bare, unstyled reference page.
    from app.routers.ui import _render, _sidebar_context

    # `request` has to reach _sidebar_context too -- it's what _device_view
    # reads the device cookie from; without it every call here saw an
    # unnamed device, same shape as the plain-TemplateResponse bug below.
    ctx = _sidebar_context(session, request)
    ctx["content_html"] = markdown_to_html(API_DOCS_MARKDOWN)
    # _render, not a bare TemplateResponse: it fills in `device_name` (from
    # `device_view`, already inside `ctx`) for _sidebar.html's own device
    # badge, and names an unnamed device on first sight. Skipping it left
    # this page's sidebar footer showing the device icon with no name, same
    # gap /guide had (see ui.py's own guide_page).
    return _render(request, session, "api_docs.html", ctx, sidebar_ctx=ctx)


@router.get("/api-docs.md")
def api_docs_markdown():
    return PlainTextResponse(API_DOCS_MARKDOWN, media_type="text/markdown")


@router.get("/llms.txt")
def llms_txt():
    """A structured, skimmable reference for an agent -- distinct from
    /api-docs.md's prose, generated from the same ROUTE_TABLE so the two
    can't drift apart on which endpoints exist (see docs_content.py)."""
    return PlainTextResponse(LLMS_TXT, media_type="text/plain")
