"""Typer entry points. Commands orchestrate; they never launch processes directly."""

from __future__ import annotations

from flowmarshal.cli.app import app, main

__all__ = ["app", "main"]
