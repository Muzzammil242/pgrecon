"""Deterministic package flattening: Oracle packages to plain
PostgreSQL schemas, typed state, and honest per-member refusals."""

from pgrecon.flatten.core import Flattening, flatten_packages

__all__ = ["Flattening", "flatten_packages"]
