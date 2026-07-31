"""In-memory case store (no persistent DB, per the constraints).

Keeps each Case alongside its Coordinator (which carries per-case mock state so
external-system behavior stays consistent across ticks and webhook callbacks).
"""
from __future__ import annotations

from .coordinator import Coordinator
from .models import Case


class CaseStore:
    def __init__(self) -> None:
        self._coordinators: dict[str, Coordinator] = {}

    def add(self, case: Case) -> Coordinator:
        coord = Coordinator(case)
        self._coordinators[case.id] = coord
        return coord

    def get(self, case_id: str) -> Coordinator | None:
        return self._coordinators.get(case_id)

    def list_cases(self) -> list[Case]:
        return [c.case for c in self._coordinators.values()]


STORE = CaseStore()
