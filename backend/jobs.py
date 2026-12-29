"""File de travail en mémoire : pas de base de données, tout disparaît après FILE_TTL_MINUTES."""

import math
import os
import shutil
import threading
import time
import uuid
import zipfile
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import audio

WORK_DIR = Path(os.getenv("WORK_DIR", "/tmp/juke"))
CONCURRENCY = max(1, int(os.getenv("CONCURRENCY", "3")))
TTL = int(os.getenv("FILE_TTL_MINUTES", "120")) * 60
# YouTube limite les visiteurs sans compte à environ 300 vidéos par heure, tous téléchargements confondus.
HOURLY_LIMIT = 300
SLOW_ABOVE = int(os.getenv("SLOW_ABOVE", "250"))
SLOW_INTERVAL = float(os.getenv("SLOW_INTERVAL_SECONDS", "12"))

ACTIVE = ("resolving", "downloading")

_recent: deque[float] = deque()  # heure de chaque téléchargement de la dernière heure
_recent_lock = threading.Lock()
_start_lock = threading.Lock()


def recent_downloads() -> int:
    with _recent_lock:
        while _recent and time.time() - _recent[0] > 3600:
            _recent.popleft()
        return len(_recent)


def used_quota() -> int:
    """Téléchargements de la dernière heure, plus ceux déjà prévus par les travaux en cours."""
    planned = sum(t.status == "waiting" for j in list(jobs.values()) if j.status == "downloading" for t in j.tracks)
    return recent_downloads() + planned


@dataclass
class Track:
    id: str
    title: str
    status: str = "waiting"  # waiting | downloading | done | failed
    progress: float = 0
    error: str | None = None


@dataclass
class Job:
    kind: str  # track | playlist
    source_id: str
    format: str = "m4a"  # clé de audio.FORMATS
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: str = "resolving"  # resolving | ready | downloading | done | error | cancelled
    title: str = ""
    error: str | None = None
    tracks: list[Track] = field(default_factory=list)
    file: Path | None = None
    filename: str = ""
    finished_at: float | None = None
    total: int = 0  # taille de la playlist complète
    first: int = 1
    last: int = 0
    slow_minutes: int | None = None  # durée estimée si le rythme est ralenti
    cancel: threading.Event = field(default_factory=threading.Event)

    @property
    def folder(self) -> Path:
        return WORK_DIR / self.id

    def view(self) -> dict:
        return {
            "id": self.id, "source_id": self.source_id, "kind": self.kind, "format": self.format, "status": self.status, "title": self.title,
            "error": self.error, "filename": self.filename,
            "size": self.file.stat().st_size if self.status == "done" and self.file else None,
            "total": self.total, "first": self.first, "last": self.last,
            "slow_minutes": self.slow_minutes, "slow_interval": SLOW_INTERVAL,
            # Nombre de musiques encore possibles à pleine vitesse.
            "fast_left": max(0, SLOW_ABOVE - used_quota()) if self.status == "ready" else None,
            "tracks": [{"id": t.id, "title": t.title, "status": t.status,
                        "progress": round(t.progress, 2), "error": t.error} for t in self.tracks],
        }


jobs: dict[str, Job] = {}


def start(kind: str, source_id: str, fmt: str) -> Job:
    job = Job(kind, source_id, fmt)
    jobs[job.id] = job
    work = _run_track if kind == "track" else _resolve_playlist
    threading.Thread(target=_run, args=(job, work), daemon=True).start()
    return job


def start_range(job: Job, first: int, last: int, fmt: str) -> None:
    """Lance le téléchargement des musiques `first` à `last` (à partir de 1, incluses)."""
    with _start_lock:
        if job.status != "ready":
            raise RuntimeError("Ce téléchargement a déjà été lancé.")
        if not 1 <= first <= last <= job.total:
            raise ValueError(f"Choisis des numéros entre 1 et {job.total}.")
        count = last - first + 1
        if used_quota() + count > SLOW_ABOVE:
            job.slow_minutes = _estimate(count)
        job.tracks = job.tracks[first - 1:last]
        job.first, job.last, job.finished_at = first, last, None
        job.format = fmt  # l'utilisateur a pu en changer entre-temps
        job.status = "downloading"
    threading.Thread(target=_run, args=(job, _run_playlist), daemon=True).start()


def _estimate(count: int) -> int:
    seconds = count * SLOW_INTERVAL
    over = recent_downloads() + count - HOURLY_LIMIT
    with _recent_lock:
        if 0 < over <= len(_recent):
            seconds = max(seconds, _recent[over - 1] + 3600 - time.time())
    return max(1, math.ceil(seconds / 60))


def cancel(job: Job) -> None:
    with _start_lock:
        job.cancel.set()
        if job.status == "ready":  # rien ne tourne, il n'y a pas de fil à attendre
            job.status = "cancelled"
            shutil.rmtree(job.folder, ignore_errors=True)


def _run(job: Job, work: Callable[[Job], str]) -> None:
    """`work` renvoie l'état dans lequel laisser le travail."""
    try:
        job.folder.mkdir(parents=True, exist_ok=True)
        status = work(job)
        job.status = "cancelled" if job.cancel.is_set() else status
    except audio.Cancelled:
        job.status = "cancelled"
    except Exception as exc:
        job.error = audio.explain(exc)
        job.status = "cancelled" if job.cancel.is_set() else "error"
    finally:
        job.finished_at = time.time()
        if job.status not in ("done", "ready"):
            shutil.rmtree(job.folder, ignore_errors=True)


def _fetch(job: Job, track: Track, folder: Path) -> Path:
    folder.mkdir(exist_ok=True)
    track.status = "downloading"
    with _recent_lock:
        _recent.append(time.time())
    path = audio.fetch(track.id, folder, job.format, lambda t: setattr(track, "title", t),
                       lambda p: setattr(track, "progress", p), job.cancel.is_set)
    track.progress = 1
    return path


def _run_track(job: Job) -> str:
    track = Track(job.source_id, "")
    job.tracks = [track]
    job.status = "downloading"
    job.file = _fetch(job, track, job.folder / "0")
    track.status = "done"
    job.title = track.title
    job.filename = audio.safe_filename(track.title) + f".{job.format}"
    return "done"


def _resolve_playlist(job: Job) -> str:
    job.title, entries = audio.list_playlist(job.source_id)
    job.tracks = [Track(i, t) for i, t in entries]
    job.total = job.last = len(entries)
    return "ready"


def _run_playlist(job: Job) -> str:
    archive_path = job.folder / "playlist.zip"
    names: set[str] = set()
    zip_lock, pace_lock = threading.Lock(), threading.Lock()

    def work(index: int, track: Track) -> None:
        if job.slow_minutes and index >= CONCURRENCY:
            with pace_lock:
                job.cancel.wait(SLOW_INTERVAL)
                while recent_downloads() >= HOURLY_LIMIT and not job.cancel.wait(5):
                    pass
        if job.cancel.is_set():
            return
        folder = job.folder / str(index)
        try:
            path = _fetch(job, track, folder)
            with zip_lock:
                # Rangé sans compression : inutile sur du M4A, et bien plus rapide sur du WAV.
                archive.write(path, _unique(audio.safe_filename(track.title), names) + f".{job.format}")
            track.status = "done"
        except audio.Cancelled:
            pass
        except Exception as exc:
            track.status, track.error = "failed", audio.explain(exc)
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_STORED) as archive:
        with ThreadPoolExecutor(CONCURRENCY) as pool:
            for index, track in enumerate(job.tracks):
                pool.submit(work, index, track)

    if job.cancel.is_set():
        raise audio.Cancelled
    if not names:
        raise audio.TrackError(f"Aucune musique n'a pu être téléchargée. {job.tracks[0].error or ''}".strip())
    job.file = archive_path
    part = "" if len(job.tracks) == job.total else f" ({job.first}-{job.last})"
    job.filename = audio.safe_filename(job.title) + part + ".zip"
    return "done"


def _unique(name: str, taken: set[str]) -> str:
    candidate, n = name, 2
    while candidate.casefold() in taken:
        candidate, n = f"{name} ({n})", n + 1
    taken.add(candidate.casefold())
    return candidate


def purge(now: float | None = None) -> None:
    now = now or time.time()
    for job in list(jobs.values()):
        if job.finished_at and now - job.finished_at > TTL:
            jobs.pop(job.id, None)
            shutil.rmtree(job.folder, ignore_errors=True)


def reset() -> None:
    """Au démarrage, les fichiers d'une exécution précédente ne servent plus à rien."""
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    for child in WORK_DIR.iterdir():
        shutil.rmtree(child, ignore_errors=True)
