"""Start the VeriAgent MCP server using stdio."""

import argparse
from pathlib import Path

from .server import create_server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, help="DuckDB file (defaults to the project Olist database)")
    parser.add_argument("--enable-rag", action="store_true", help="Expose local hybrid metric retrieval")
    args = parser.parse_args()
    create_server(args.database, enable_rag=args.enable_rag).run(transport="stdio")


if __name__ == "__main__":
    main()
