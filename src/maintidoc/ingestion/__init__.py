"""Ingestion des documents du corpus MaintiDoc."""

from maintidoc.ingestion.pipeline import RapportIngestion, ingerer

__all__ = ["RapportIngestion", "ingerer"]
