"""The MCP server: Streamable HTTP, mounted at /mcp inside this same FastAPI
app (see app/main.py::create_app). See server.py for the ASGI app itself and
registry.py::TOOL_TABLE for the anti-drift list every tool name is checked
against.
"""
