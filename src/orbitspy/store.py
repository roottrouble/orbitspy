"""In-memory satellite catalog merged from all enabled sources."""

from __future__ import annotations

import threading
from typing import Dict, Iterable, List, Optional

from .tle import Elements


class Catalog:
    def __init__(self):
        self._lock = threading.RLock()
        self._by_id: Dict[int, Elements] = {}
        self._sources: Dict[int, List[str]] = {}

    def replace(self, elements: Iterable[Elements]) -> None:
        """Rebuild from *elements* (ordered by source priority).

        For each object the element set with the newest epoch wins; on a tie
        the earlier source in the list wins.
        """
        by_id: Dict[int, Elements] = {}
        srcs: Dict[int, List[str]] = {}
        for el in elements:
            cur = by_id.get(el.catnr)
            if cur is None or el.epoch_jd > cur.epoch_jd + 1e-9:
                by_id[el.catnr] = el
            lst = srcs.setdefault(el.catnr, [])
            if el.source not in lst:
                lst.append(el.source)
        with self._lock:
            self._by_id, self._sources = by_id, srcs

    def __len__(self) -> int:
        return len(self._by_id)

    def get(self, catnr: int) -> Optional[Elements]:
        with self._lock:
            return self._by_id.get(catnr)

    def sources_for(self, catnr: int) -> List[str]:
        with self._lock:
            return list(self._sources.get(catnr, []))

    def find_name(self, name: str) -> List[Elements]:
        q = name.strip().lower()
        with self._lock:
            return [e for e in self._by_id.values() if q in e.name.lower()]

    def search(self, query: str = "", limit: int = 50) -> List[Elements]:
        q = query.strip().lower()
        with self._lock:
            vals = list(self._by_id.values())
        if not q:
            vals.sort(key=lambda e: e.name.lower())
            return vals[:limit]
        exact, starts, contains = [], [], []
        for e in vals:
            n = e.name.lower()
            if q.isdigit() and str(e.catnr) == q:
                exact.append(e)
            elif n == q:
                exact.append(e)
            elif n.startswith(q):
                starts.append(e)
            elif q in n or (q.isdigit() and str(e.catnr).startswith(q)):
                contains.append(e)
        for lst in (starts, contains):
            lst.sort(key=lambda e: e.name.lower())
        return (exact + starts + contains)[:limit]
