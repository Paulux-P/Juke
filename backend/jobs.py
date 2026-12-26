"""File de travail en mémoire : pas de base de données, tout disparaît après FILE_TTL_MINUTES."""

import os
import shutil
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import audio

WORK_DIR = Path(os.getenv("WORK_DIR", "/tmp/pochette"))
CONCURRENCY = max(1, int(os.getenv("CONCURRENCY", "3")))
TTL = int(os.getenv("FILE_TTL_MINUTES", "120")) * 60
# YouTube limite les visiteurs sans compte à environ 300 vidéos par heure.
SLOW_ABOVE = int(os.getenv("SLOW_ABOVE", "250"))
SLOW_INTERVAL = float(os.getenv("SLOW_INTERVAL_SECONDS", "12"))

ACTIVE = ("resolving", "downloading")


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
    status: str = "resolving"  # resolving | downloading | done | error | cancelled
    title: str = ""
    error: str | None = None
    tracks: list[Track] = field(default_factory=list)
    file: Path | None = None
    filename: str = ""
    finished_at: float | None = None
    cancel: threading.Event = field(default_factory=threading.Event)

    @property
    def folder(self) -> Path:
        return WORK_DIR / self.id

    @property
    def slow(self) -> bool:
        return self.kind == "playlist" and len(self.tracks) > SLOW_ABOVE

    def view(self) -> dict:
        return {
            "id": self.id, "kind": self.kind, "format": self.format, "status": self.status, "title": self.title,
            "error": self.error, "filename": self.filename,
            "size": self.file.stat().st_size if self.status == "done" and self.file else None,
            "slow_minutes": round(len(self.tracks) * SLOW_INTERVAL / 60) if self.slow else None,
            "tracks": [{"id": t.id, "title": t.title, "status": t.status,
                        "progress": round(t.progress, 2), "error": t.error} for t in self.tracks],
        }


jobs: dict[str, Job] = {}


def start(kind: str, source_id: str, fmt: str) -> Job:
    job = Job(kind, source_id, fmt)
    jobs[job.id] = job
    threading.Thread(target=_run, args=(job,), daemon=True).start()
    return job


def _run(job: Job) -> None:
    try:
        job.folder.mkdir(parents=True)
        (_run_track if job.kind == "track" else _run_playlist)(job)
        job.status = "cancelled" if job.cancel.is_set() else "done"
    except audio.Cancelled:
        job.status = "cancelled"
    except Exception as exc:
        job.error = audio.explain(exc)
        job.status = "cancelled" if job.cancel.is_set() else "error"
    finally:
        job.finished_at = time.time()
        if job.status != "done":
            shutil.rmtree(job.folder, ignore_errors=True)


def _fetch(job: Job, track: Track, folder: Path) -> Path:
    folder.mkdir(exist_ok=True)
    track.status = "downloading"
    path = audio.fetch(track.id, folder, job.format, lambda t: setattr(track, "title", t),
                       lambda p: setattr(track, "progress", p), job.cancel.is_set)
    track.progress = 1
    return path


def _run_track(job: Job) -> None:
    track = Track(job.source_id, "")
    job.tracks = [track]
    job.status = "downloading"
    job.file = _fetch(job, track, job.folder / "0")
    track.status = "done"
    job.title = track.title
    job.filename = audio.safe_filename(track.title) + f".{job.format}"


def _run_playlist(job: Job) -> None:
    job.title, entries = audio.list_playlist(job.source_id)
    job.tracks = [Track(i, t) for i, t in entries]
    job.status = "downloading"

    archive_path = job.folder / "playlist.zip"
    names: set[str] = set()
    zip_lock, pace_lock = threading.Lock(), threading.Lock()

    def work(index: int, track: Track) -> None:
        if job.slow and index >= CONCURRENCY:
            with pace_lock:
                job.cancel.wait(SLOW_INTERVAL)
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
    job.filename = audio.safe_filename(job.title) + ".zip"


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
