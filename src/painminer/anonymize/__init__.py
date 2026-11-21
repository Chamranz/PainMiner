"""Anonymization applied to every collected item before it reaches the database."""

from painminer.anonymize.anonymizer import Anonymizer
from painminer.anonymize.author_hash import author_hash

__all__ = ["Anonymizer", "author_hash"]
