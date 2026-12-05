"""조회 캐시: 같은 사업자번호를 보관 기간 안에 다시 조회하지 않는다.

- 공공데이터: 하루 호출 한도를 아낀다.
- 볼타: 같은 회사를 다시 조회해 또 과금되는 일을 막는다 (캐시에서 나온 건은 0원).
SQLite 파일 하나(DATA_DIR/cache.db)에 출처·번호별로 응답을 저장한다. "없음"(None)도 저장한다.
"""
from __future__ import annotations

import json
import sqlite3
import time

from .base import digits


class LookupCache:
    def __init__(self, path: str, ttl_days: float = 30):
        self.ttl = ttl_days * 86400
        self.db = sqlite3.connect(path, timeout=30)
        self.db.execute("CREATE TABLE IF NOT EXISTS lookups (source TEXT, k TEXT, payload TEXT, at REAL, "
                        "PRIMARY KEY (source, k))")
        self.db.commit()

    def get(self, source: str, key: str):
        """(있음, 값). 기간이 지난 것은 없는 것으로 본다."""
        row = self.db.execute("SELECT payload, at FROM lookups WHERE source=? AND k=?",
                              (source, key)).fetchone()
        if not row or time.time() - row[1] > self.ttl:
            return False, None
        return True, json.loads(row[0])

    def put(self, source: str, key: str, value) -> None:
        self.db.execute("INSERT OR REPLACE INTO lookups VALUES (?,?,?,?)",
                        (source, key, json.dumps(value, ensure_ascii=False), time.time()))
        self.db.commit()

    def purge(self) -> int:
        n = self.db.execute("DELETE FROM lookups WHERE at < ?", (time.time() - self.ttl,)).rowcount
        self.db.commit()
        return n


class Cached:
    """출처를 감싸 지정한 메서드의 결과를 캐시한다. 첫 인자(사업자번호 등)가 키다.

    last_cached: 바로 앞 호출이 캐시에서 나왔는지 (볼타 과금 계산에 쓴다).
    오류(예외)는 저장하지 않는다.
    """

    def __init__(self, inner, cache: LookupCache, source: str, methods: tuple[str, ...]):
        self._inner, self._cache, self._source, self._methods = inner, cache, source, methods
        self.last_cached = False
        self.hits = 0

    def __getattr__(self, name):
        target = getattr(self._inner, name)
        if name not in self._methods:
            return target

        def call(key, *args, **kw):
            k = digits(key) or str(key)
            found, value = self._cache.get(f"{self._source}.{name}", k)
            self.last_cached = found
            if found:
                self.hits += 1
                return value
            value = target(key, *args, **kw)
            self._cache.put(f"{self._source}.{name}", k, value)
            return value
        return call


def wrap_sources(src, cache: LookupCache, bolta: bool = True):
    """Sources 의 각 출처에 캐시를 씌운다. 국세청 상태조회는 한 번에 100건씩이라 씌우지 않는다."""
    if src.comwel is not None:
        src.comwel = Cached(src.comwel, cache, "comwel", ("lookup",))
    if src.nps is not None:
        src.nps = Cached(src.nps, cache, "nps", ("lookup",))
    if src.fsc is not None:
        src.fsc = Cached(src.fsc, cache, "fsc", ("find_crno", "revenue"))
    if bolta and src.bolta is not None:
        src.bolta = Cached(src.bolta, cache, "bolta", ("detail",))
    return src
