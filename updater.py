"""In-app GitHub Releases auto-updater with SHA-256 verification and silent Inno Setup install."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import requests

from version import GITHUB_RELEASES_API, __version__


@dataclass(frozen=True)
class UpdateInfo:
    current_version: str
    latest_version: str
    release_url: str
    release_notes: str
    installer_name: str
    installer_url: str
    installer_size: int
    sha256_expected: str | None = None


def parse_semver(version_str: str) -> tuple[int, ...]:
    """Parse version strings like 'v1.2.0' or '1.2.0' into comparable integer tuples."""
    cleaned = version_str.strip().lstrip("vV")
    nums = re.findall(r"\d+", cleaned)
    return tuple(int(n) for n in nums[:4]) if nums else (0,)


def is_newer_version(latest: str, current: str = __version__) -> bool:
    """Return True if latest semver is strictly newer than current."""
    lat = parse_semver(latest)
    cur = parse_semver(current)
    max_len = max(len(lat), len(cur))
    lat_pad = lat + (0,) * (max_len - len(lat))
    cur_pad = cur + (0,) * (max_len - len(cur))
    return lat_pad > cur_pad


def _parse_sha256sums(text: str, target_filename: str) -> str | None:
    target_cf = target_filename.casefold()
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2:
            digest = parts[0].strip().lower()
            fname = parts[-1].lstrip("*").strip().casefold()
            if fname == target_cf and len(digest) == 64 and all(c in "0123456789abcdef" for c in digest):
                return digest
    return None


def check_for_updates(
    current_version: str = __version__,
    api_url: str = GITHUB_RELEASES_API,
    timeout: float = 6.0,
) -> UpdateInfo | None:
    """Query GitHub Releases latest endpoint; return UpdateInfo if a newer Setup.exe exists."""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"tft-blacklist-checker/{current_version}",
    }
    resp = requests.get(api_url, headers=headers, timeout=timeout)
    if resp.status_code != 200:
        return None
    data = resp.json()
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None

    tag_name = str(data.get("tag_name") or "").strip()
    if not tag_name or not is_newer_version(tag_name, current_version):
        return None

    assets = data.get("assets") or []
    installer_asset = None
    sha_asset = None
    for asset in assets:
        name = str(asset.get("name") or "")
        low = name.lower()
        if low.endswith(".exe") and "setup" in low:
            installer_asset = asset
        elif low in ("sha256sums.txt", "checksums.txt"):
            sha_asset = asset

    if installer_asset is None:
        return None

    expected_sha: str | None = None
    if sha_asset and sha_asset.get("browser_download_url"):
        try:
            r_sha = requests.get(
                str(sha_asset["browser_download_url"]), headers=headers, timeout=timeout
            )
            if r_sha.status_code == 200:
                expected_sha = _parse_sha256sums(r_sha.text, str(installer_asset["name"]))
        except Exception:
            expected_sha = None

    return UpdateInfo(
        current_version=current_version,
        latest_version=tag_name.lstrip("vV"),
        release_url=str(data.get("html_url") or ""),
        release_notes=str(data.get("body") or "").strip(),
        installer_name=str(installer_asset["name"]),
        installer_url=str(installer_asset["browser_download_url"]),
        installer_size=int(installer_asset.get("size") or 0),
        sha256_expected=expected_sha,
    )


def download_update_installer(
    info: UpdateInfo,
    on_progress: Callable[[str, float], None] | None = None,
) -> Path:
    """Download the Setup.exe into a temporary directory and verify SHA-256 if published."""
    dl_dir = Path(tempfile.gettempdir()) / "tft-blacklist-checker-updates"
    dl_dir.mkdir(parents=True, exist_ok=True)
    target = dl_dir / info.installer_name

    hasher = hashlib.sha256()
    written = 0
    total = info.installer_size

    headers = {"User-Agent": f"tft-blacklist-checker/{info.current_version}"}
    with requests.get(info.installer_url, headers=headers, stream=True, timeout=60) as resp:
        resp.raise_for_status()
        if total <= 0:
            total = int(resp.headers.get("content-length") or 0)
        with target.open("wb") as fh:
            for chunk in resp.iter_content(chunk_size=131072):
                if not chunk:
                    continue
                fh.write(chunk)
                hasher.update(chunk)
                written += len(chunk)
                if on_progress:
                    frac = (written / total) if total > 0 else 0.0
                    mb_done = written / (1024 * 1024)
                    mb_tot = total / (1024 * 1024) if total > 0 else 0.0
                    label = (
                        f"Downloading v{info.latest_version}: {mb_done:.1f} / {mb_tot:.1f} MB..."
                        if mb_tot > 0
                        else f"Downloading v{info.latest_version}: {mb_done:.1f} MB..."
                    )
                    on_progress(label, min(0.99, frac))

    actual_sha = hasher.hexdigest().lower()
    if info.sha256_expected and actual_sha != info.sha256_expected.lower():
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise ValueError(
            f"SHA-256 checksum mismatch for {info.installer_name} "
            f"(expected {info.sha256_expected[:12]}..., got {actual_sha[:12]}...)"
        )

    if on_progress:
        on_progress(f"Launching installer for v{info.latest_version}...", 1.0)
    return target


def launch_installer_and_replace(installer_path: Path) -> None:
    """Start the Inno Setup installer in silent upgrade mode; caller should exit immediately after."""
    if sys.platform != "win32":
        raise RuntimeError("Windows installer launch is only supported on Windows")

    args = [
        str(installer_path),
        "/SILENT",
        "/CLOSEAPPLICATIONS",
        "/RESTARTAPPLICATIONS",
        "/NORESTART",
        "/LAUNCHAPP=1",
    ]
    creation_flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    subprocess.Popen(
        args,
        cwd=str(installer_path.parent),
        close_fds=True,
        creationflags=creation_flags,
    )
    os.environ["TFT_BC_UPDATING"] = "1"
