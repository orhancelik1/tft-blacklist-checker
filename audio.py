"""Non-blocking Windows audio cues via winsound.Beep."""

from __future__ import annotations

import queue
import sys
import threading
from typing import Any

if sys.platform == "win32":
    import winsound
else:  # pragma: no cover
    winsound = None


class AudioFeedback:
    """Asynchronous short beep player with optional blacklisted-only alert mode."""

    def __init__(self, audio_cfg: dict[str, Any]) -> None:
        self.enabled = bool(audio_cfg.get("enabled", True))
        self.only_on_blacklisted = bool(audio_cfg.get("only_on_blacklisted", True))
        self._cues: dict[str, list[tuple[int, int]]] = {}

        for name, tones in audio_cfg.get("cues", {}).items():
            parsed: list[tuple[int, int]] = []
            for tone in tones:
                if isinstance(tone, (list, tuple)) and len(tone) == 2:
                    freq = max(37, min(32767, int(tone[0])))
                    dur = max(10, min(2000, int(tone[1])))
                    parsed.append((freq, dur))
            if parsed:
                self._cues[name] = parsed

        self._queue: queue.Queue[list[tuple[int, int]] | None] = queue.Queue(maxsize=4)
        self._stop_event = threading.Event()
        self._worker = threading.Thread(
            target=self._run, name="AudioFeedbackWorker", daemon=True
        )
        self._worker.start()

    def play(self, cue_name: str) -> None:
        """Queue a named audio cue without blocking the caller."""
        if not self.enabled or winsound is None:
            return
        if self.only_on_blacklisted and cue_name != "blacklisted":
            return
        tones = self._cues.get(cue_name)
        if not tones:
            return
        while True:
            try:
                self._queue.put_nowait(tones)
                return
            except queue.Full:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    pass

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                tones = self._queue.get(timeout=0.25)
            except queue.Empty:
                continue
            if tones is None:
                return
            for freq, dur in tones:
                if self._stop_event.is_set():
                    return
                try:
                    winsound.Beep(freq, dur)
                except RuntimeError:
                    break

    def close(self) -> None:
        self._stop_event.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
