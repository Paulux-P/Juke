import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import jobs
import links


@asynccontextmanager
async def lifespan(_: FastAPI):
    jobs.reset()

    async def cleaner():
        while True:
            await asyncio.sleep(60)
            await asyncio.to_thread(jobs.purge)

    task = asyncio.create_task(cleaner())
    yield
    task.cancel()
    for job in jobs.jobs.values():
        job.cancel.set()


app = FastAPI(title="Juke", lifespan=lifespan)


class NewJob(BaseModel):
    url: str = Field(max_length=2000)
    scope: Literal["track", "playlist"] | None = None
    format: Literal["m4a", "wav"] = "m4a"


class Range(BaseModel):
    first: int
    last: int
    format: Literal["m4a", "wav"] = "m4a"


def _get(job_id: str) -> jobs.Job:
    job = jobs.jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Ce téléchargement a expiré.")
    return job


@app.get("/api/health")
def health():
    return {"ok": True}


@app.post("/api/jobs", status_code=201)
def create(body: NewJob):
    try:
        link = links.parse(body.url)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    if link.video_id and link.playlist_id and not body.scope:
        # Le lien désigne une vidéo dans une playlist : c'est à l'utilisateur de choisir.
        raise HTTPException(409, "Ce lien contient une musique et une playlist.")
    if link.playlist_id and (body.scope == "playlist" or not link.video_id):
        return jobs.start("playlist", link.playlist_id, body.format).view()
    return jobs.start("track", link.video_id, body.format).view()


@app.get("/api/jobs/{job_id}")
def read(job_id: str):
    return _get(job_id).view()


@app.post("/api/jobs/{job_id}/start")
def start(job_id: str, body: Range):
    job = _get(job_id)
    try:
        jobs.start_range(job, body.first, body.last, body.format)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    return job.view()


@app.delete("/api/jobs/{job_id}", status_code=204)
def cancel(job_id: str):
    jobs.cancel(_get(job_id))


@app.get("/api/jobs/{job_id}/file")
def download(job_id: str):
    job = _get(job_id)
    if job.status != "done" or not job.file:
        raise HTTPException(409, "Le fichier n'est pas encore prêt.")
    media = {"m4a": "audio/mp4", "wav": "audio/wav"}[job.format] if job.kind == "track" else "application/zip"
    return FileResponse(job.file, media_type=media, filename=job.filename)


static = Path(os.getenv("STATIC_DIR", Path(__file__).parent / "static"))
if static.is_dir():
    app.mount("/", StaticFiles(directory=static, html=True))
