"""FastAPI + SSE backend for VeriAgent Studio."""

from .server import create_app

__all__ = ["create_app"]
