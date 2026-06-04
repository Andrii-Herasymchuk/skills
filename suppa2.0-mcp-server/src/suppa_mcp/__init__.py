import sys

from suppa_mcp.server import mcp

__version__ = "1.0.0"


def _banner() -> str:
    from suppa_mcp import config
    return (
        f"suppa-mcp v{__version__} | base={config.BASE_URL} "
        f"| key={config.masked_key()} | lang={config.LANG} tz={config.TZ}"
    )


def _check() -> int:
    """Print resolved config and verify the API token by calling the platform."""
    from suppa_mcp import config
    from suppa_mcp.tools import entity

    print(_banner())
    if not config.API_KEY:
        print("ERROR: SUPPA_API_KEY is not set. Add it to .env or the client env block.")
        return 1
    try:
        import json
        res = json.loads(entity.list_entities(""))
        n = len(res) if isinstance(res, list) else "?"
        print(f"OK: connected to {config.BASE_URL} — {n} entities visible.")
        return 0
    except Exception as ex:  # noqa: BLE001
        print(f"ERROR: could not reach Suppa: {ex}")
        return 1


def main():
    """Entry point. Runs the MCP stdio server, or a helper if a flag is passed."""

    args = sys.argv[1:]
    if "--help" in args or "-h" in args:
        print(_banner())
        print(
            "\nUsage: suppa-mcp [--check] [--version]\n"
            "  (no args)   Run the MCP server over stdio (for MCP clients).\n"
            "  --check     Verify configuration and connectivity, then exit.\n"
            "  --version   Print version and exit.\n"
        )
        return
    if "--version" in args:
        print(__version__)
        return
    if "--check" in args:
        raise SystemExit(_check())

    # Log a one-line banner to stderr (never stdout — stdout is the MCP channel).
    print(_banner(), file=sys.stderr)
    mcp.run()


if __name__ == "__main__":
    main()
