"""Typed v1 Neo4j adapter. Legacy graph tools are separate optional imports."""

from .provider import Provider, Writer

API_VERSION = 1
__all__ = ["API_VERSION", "Provider", "Writer"]
