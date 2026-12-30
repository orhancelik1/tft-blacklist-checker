"""TFT Public Blacklist API client with thread-safe TTL cache and in-flight deduplication."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable

import requests


@dataclass(frozen=True)
class BlacklistLookupResult:
    """Normalized response from the TFT Public Blacklist API."""

    tag: str
    status: str  # "clean", "blacklisted", "rate_limited", "error"
    blacklisted: bool
    linked: bool | None = None
    reason: str | None = None
    when: str | None = None
    category: str | None = None
    cached: bool = False
    elapsed_ms: float = 0.0
    error_message: str | None = None

    @property
    def formatted_when(self) -> str:
        """Return compact YYYY-MM-DD display date from ISO-8601 timestamp."""
        if not self.when:
            return ""
        raw = self.when.strip()
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            return raw[:10]


@dataclass
class _CacheEntry:
    result: BlacklistLookupResult
    expires_at: float


class TftBlacklistClient:
    """Non-blocking-friendly HTTPS client for GET https://api.tftrove.com/blacklist/check."""

    def __init__(
        self,
        api_cfg: dict[str, Any],
        session: requests.Session | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.base_url = str(
            api_cfg.get("base_url", "https://api.tftrove.com/blacklist/check")
        ).strip()
        self.timeout_seconds = float(api_cfg.get("timeout_seconds", 4.5))
        self.clean_ttl_seconds = float(api_cfg.get("clean_ttl_seconds", 600))
        self.blacklisted_ttl_seconds = float(api_cfg.get("blacklisted_ttl_seconds", 1800))

        self._clock = clock
        self._owns_session = session is None
        self._session = session if session is not None else requests.Session()
        self._session.headers.update(
            {
                "User-Agent": "tft-blacklist-checker/1.1",
                "Accept": "application/json",
            }
        )

        self._lock = threading.Lock()
        self._cache: dict[str, _CacheEntry] = {}
        self._inflight: dict[str, threading.Event] = {}

    @staticmethod
    def _norm(tag: str) -> str:
        return tag.strip().casefold()

    def clear_cache(self) -> int:
        """Clear all cached lookup entries and return how many entries were removed."""
        with self._lock:
            count = len(self._cache)
            self._cache.clear()
            return count

    def cache_size(self) -> int:
        now = self._clock()
        with self._lock:
            expired = [k for k, entry in self._cache.items() if entry.expires_at <= now]
            for k in expired:
                self._cache.pop(k, None)
            return len(self._cache)

    def get_cached(self, tag: str) -> BlacklistLookupResult | None:
        key = self._norm(tag)
        now = self._clock()
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                return None
            if entry.expires_at <= now:
                self._cache.pop(key, None)
                return None
            return BlacklistLookupResult(
                tag=tag,
                status=entry.result.status,
                blacklisted=entry.result.blacklisted,
                linked=entry.result.linked,
                reason=entry.result.reason,
                when=entry.result.when,
                category=entry.result.category,
                cached=True,
                elapsed_ms=0.0,
                error_message=None,
            )

    def check(self, tag: str, bypass_cache: bool = False) -> BlacklistLookupResult:
        """Query TFT Public Blacklist API with TTL caching and in-flight deduplication."""
        clean_tag = tag.strip()
        key = self._norm(clean_tag)

        if not bypass_cache:
            cached = self.get_cached(clean_tag)
            if cached is not None:
                return cached

        # In-flight deduplication: wait if another worker is already querying this exact tag
        wait_event: threading.Event | None = None
        own_event: threading.Event | None = None
        with self._lock:
            if not bypass_cache:
                existing_entry = self._cache.get(key)
                if existing_entry is not None and existing_entry.expires_at > self._clock():
                    r = existing_entry.result
                    return BlacklistLookupResult(
                        tag=clean_tag,
                        status=r.status,
                        blacklisted=r.blacklisted,
                        linked=r.linked,
                        reason=r.reason,
                        when=r.when,
                        category=r.category,
                        cached=True,
                    )
            if key in self._inflight:
                wait_event = self._inflight[key]
            else:
                own_event = threading.Event()
                self._inflight[key] = own_event

        if wait_event is not None:
            wait_event.wait(timeout=self.timeout_seconds + 1.0)
            cached_after = self.get_cached(clean_tag)
            if cached_after is not None:
                return cached_after
            # If the in-flight request failed, fall through to retry once
            return self._fetch_direct(clean_tag)

        try:
            result = self._fetch_direct(clean_tag)
            if result.status in ("clean", "blacklisted"):
                ttl = (
                    self.blacklisted_ttl_seconds
                    if result.blacklisted
                    else self.clean_ttl_seconds
                )
                if ttl > 0:
                    with self._lock:
                        self._cache[key] = _CacheEntry(
                            result=result,
                            expires_at=self._clock() + ttl,
                        )
            return result
        finally:
            if own_event is not None:
                with self._lock:
                    self._inflight.pop(key, None)
                own_event.set()

    def _fetch_direct(self, tag: str) -> BlacklistLookupResult:
        t0 = time.perf_counter()
        try:
            # requests params safely percent-encodes '#' as '%23' and UTF-8 Cyrillic characters
            resp = self._session.get(
                self.base_url,
                params={"term": tag},
                timeout=self.timeout_seconds,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
        except requests.Timeout:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return BlacklistLookupResult(
                tag=tag,
                status="error",
                blacklisted=False,
                elapsed_ms=elapsed_ms,
                error_message=f"TFT API timeout (>{self.timeout_seconds:.1f}s)",
            )
        except requests.RequestException as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return BlacklistLookupResult(
                tag=tag,
                status="error",
                blacklisted=False,
                elapsed_ms=elapsed_ms,
                error_message=f"Network error: {exc.__class__.__name__}",
            )

        if resp.status_code == 429:
            return BlacklistLookupResult(
                tag=tag,
                status="rate_limited",
                blacklisted=False,
                elapsed_ms=elapsed_ms,
                error_message="TFT API rate-limited (HTTP 429)",
            )

        if resp.status_code != 200:
            return BlacklistLookupResult(
                tag=tag,
                status="error",
                blacklisted=False,
                elapsed_ms=elapsed_ms,
                error_message=f"TFT API returned HTTP {resp.status_code}",
            )

        try:
            data = resp.json()
            if not isinstance(data, dict):
                raise ValueError("Expected JSON object")
        except Exception:
            return BlacklistLookupResult(
                tag=tag,
                status="error",
                blacklisted=False,
                elapsed_ms=elapsed_ms,
                error_message="Invalid JSON from TFT API",
            )

        is_blacklisted = bool(data.get("blacklisted", False))
        raw_linked = data.get("linked")
        is_linked = bool(raw_linked) if isinstance(raw_linked, bool) else None
        reason = str(data["reason"]).strip() if data.get("reason") else None
        when = str(data["when"]).strip() if data.get("when") else None
        category = str(data["category"]).strip() if data.get("category") else None

        return BlacklistLookupResult(
            tag=tag,
            status="blacklisted" if is_blacklisted else "clean",
            blacklisted=is_blacklisted,
            linked=is_linked,
            reason=reason,
            when=when,
            category=category,
            cached=False,
            elapsed_ms=elapsed_ms,
        )

    def close(self) -> None:
        if self._owns_session:
            self._session.close()
