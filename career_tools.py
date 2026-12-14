"""Stable absolute script entry point for MCP clients with any working directory."""
if __name__ == "__main__":
    from app.career_mcp import mcp

    mcp.run(transport="stdio")
