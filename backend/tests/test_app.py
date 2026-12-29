"""Tests sans accès à YouTube : le vrai yt-dlp télécharge depuis un petit serveur HTTP local."""

import functools
import http.server
import io
import json
import struct
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest
import yt_dlp
from fastapi.testclient import TestClient
from mutagen.wave import WAVE

sys.path.insert(0, str(Path(__file__).parent.parent))
import audio  # noqa: E402
import jobs  # noqa: E402
import links  # noqa: E402
import main  # noqa: E402

V = "aaaaaaaaaa"
RealYDL = yt_dlp.YoutubeDL


def sh(*args):
    return subprocess.run(args, check=True, capture_output=True).stdout


@pytest.fixture(scope="session")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("media")
    tone = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=3"]
    sh(*tone, "-c:a", "aac", str(d / "a.m4a"))
    sh(*tone, "-c:a", "libopus", str(d / "a.webm"))
    # Bleu sur les côtés, rouge dans le carré central ; version 4:3 avec bandes noires.
    wide = "color=blue:s=1280x720,drawbox=x=280:y=0:w=720:h=720:color=red:t=fill"
    sh("ffmpeg", "-v", "error", "-f", "lavfi", "-i", wide, "-frames:v", "1", str(d / "wide.webp"))
    sh("ffmpeg", "-v", "error", "-f", "lavfi", "-i", wide + ",scale=480:270,pad=480:360:0:45", "-frames:v", "1", str(d / "old.jpg"))

    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a): ...

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(d)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture
def client(media, tmp_path, monkeypatch):
    def fmt(ext, codec, abr):
        return {"format_id": ext, "url": f"{media}/a.{ext}", "ext": ext, "vcodec": "none", "acodec": codec, "abr": abr}

    m4a, webm = fmt("m4a", "mp4a.40.2", 129), fmt("webm", "opus", 140)
    videos = {
        V + "1": {"title": "Été / nuit : l'aube?", "formats": [m4a, webm], "thumb": "wide.webp"},
        V + "2": {"title": "Même titre", "formats": [webm], "thumb": "old.jpg"},
        V + "3": {"title": "Même titre", "formats": [m4a, webm], "thumb": "wide.webp"},
        V + "5": {"title": "Direct", "formats": [m4a], "thumb": "wide.webp", "live_status": "is_live", "is_live": True},
    }

    class FakeYDL(RealYDL):
        def extract_info(self, url, download=True, **kw):
            if "playlist" in url:
                return {"title": "Ma: playlist", "entries": [{"id": V + str(i), "title": f"n{i}"} for i in range(1, 6)]}
            vid = url[-11:]
            if vid not in videos:
                raise yt_dlp.utils.DownloadError(f"ERROR: [youtube] {vid}: Private video. Sign in if you've been granted access")
            v = dict(videos[vid])
            thumb = v.pop("thumb")
            info = v | {"id": vid, "channel": "Ma chaîne", "extractor": "youtube", "extractor_key": "Youtube", "webpage_url": url,
                        "thumbnails": [{"url": f"{media}/{thumb}", "preference": 1}, {"url": f"{media}/404.jpg", "preference": 2}]}
            return self.process_ie_result(info, download=download)

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYDL)
    monkeypatch.setattr(jobs, "WORK_DIR", tmp_path / "work")
    jobs.jobs.clear()
    jobs._recent.clear()
    with TestClient(main.app) as c:
        yield c


def wait(client, job_id):
    for _ in range(300):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] not in jobs.ACTIVE:
            return job
        time.sleep(0.05)
    raise AssertionError(job)


def run(client, first=1, last=None, **body):
    r = client.post("/api/jobs", json=body)
    assert r.status_code == 201, r.text
    job = wait(client, r.json()["id"])
    if job["status"] == "ready":
        r = client.post(f"/api/jobs/{job['id']}/start", json={"first": first, "last": last or job["total"], "format": job["format"]})
        assert r.status_code == 200, r.text
        job = wait(client, job["id"])
    return job


def check_m4a(path, title):
    p = json.loads(sh("ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)))
    tags = p["format"]["tags"]
    assert (tags["title"], tags["artist"]) == (title, "Ma chaîne")
    a, v = p["streams"]
    assert a["codec_name"] == "aac" and v["disposition"]["attached_pic"] == 1
    assert v["width"] == v["height"]
    px = sh("ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v", "-f", "rawvideo", "-pix_fmt", "rgb24", "-")
    n = v["width"]
    for x, y in [(4, 4), (n - 5, 4), (4, n - 5), (n // 2, n // 2)]:
        r, g, b = px[(y * n + x) * 3:][:3]
        assert r > 180 and g < 60 and b < 60, (x, y, r, g, b)
    return n


def test_track(client, tmp_path):
    job = run(client, url=f"https://youtu.be/{V}1?si=xyz")
    assert job["status"] == "done", job
    r = client.get(f"/api/jobs/{job['id']}/file")
    assert "attachment" in r.headers["content-disposition"]
    f = tmp_path / "t.m4a"
    f.write_bytes(r.content)
    assert check_m4a(f, "Été / nuit : l'aube?") == 720
    assert job["filename"] == "Été nuit l'aube.m4a"


def test_playlist(client, tmp_path):
    job = run(client, url="https://www.youtube.com/playlist?list=PLxyz")
    assert job["status"] == "done", job
    assert [t["status"] for t in job["tracks"]] == ["done", "done", "done", "failed", "failed"]
    assert job["tracks"][3]["error"] == "Vidéo ou playlist privée"
    assert "Direct" in job["tracks"][4]["error"]
    assert job["filename"] == "Ma playlist.zip"
    z = zipfile.ZipFile(io.BytesIO(client.get(f"/api/jobs/{job['id']}/file").content))
    assert sorted(z.namelist()) == ["Même titre (2).m4a", "Même titre.m4a", "Été nuit l'aube.m4a"]
    z.extractall(tmp_path / "x")
    sizes = {check_m4a(tmp_path / "x" / n, "Même titre") for n in z.namelist() if n.startswith("Même")}
    assert sizes == {270, 720}  # 270 : bandes noires de la miniature 4:3 retirées


def check_wav(data, title, size):
    # En-tête de 44 octets, PCM simple, son juste après : le cas que tous les lecteurs savent lire.
    assert data[:4] == b"RIFF" and data[8:16] == b"WAVEfmt " and data[36:40] == b"data"
    assert struct.unpack("<HHIIHH", data[20:36]) == (1, 2, 44100, 176400, 4, 16)
    assert struct.unpack("<I", data[4:8])[0] == len(data) - 8
    w = WAVE(io.BytesIO(data))
    assert 2.9 < w.info.length < 3.2
    assert (str(w.tags["TIT2"]), str(w.tags["TPE1"])) == (title, "Ma chaîne")
    img = w.tags.getall("APIC")[0].data
    px = subprocess.run(["ffmpeg", "-v", "error", "-i", "-", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                        input=img, check=True, capture_output=True).stdout
    assert len(px) == size * size * 3 and px[0] > 180 and px[2] < 60


def test_wav(client):
    job = run(client, url=f"https://youtu.be/{V}1", format="wav")
    assert job["status"] == "done", job
    assert job["filename"] == "Été nuit l'aube.wav"
    r = client.get(f"/api/jobs/{job['id']}/file")
    assert r.headers["content-type"] == "audio/wav"
    check_wav(r.content, "Été / nuit : l'aube?", 720)


def test_wav_playlist(client):
    job = run(client, url="https://www.youtube.com/playlist?list=PLxyz", format="wav")
    z = zipfile.ZipFile(io.BytesIO(client.get(f"/api/jobs/{job['id']}/file").content))
    assert sorted(z.namelist()) == ["Même titre (2).wav", "Même titre.wav", "Été nuit l'aube.wav"]
    check_wav(z.read("Été nuit l'aube.wav"), "Été / nuit : l'aube?", 720)
    assert client.post("/api/jobs", json={"url": f"https://youtu.be/{V}1", "format": "exe"}).status_code == 422


def test_ambiguous_link(client):
    url = f"https://www.youtube.com/watch?v={V}1&list=PLxyz"
    assert client.post("/api/jobs", json={"url": url}).status_code == 409
    assert run(client, url=url, scope="track")["kind"] == "track"
    assert run(client, url=url, scope="playlist")["kind"] == "playlist"


def test_errors(client):
    job = run(client, url=f"https://youtu.be/{V}9")
    assert (job["status"], job["error"]) == ("error", "Vidéo ou playlist privée")
    assert client.get(f"/api/jobs/{job['id']}/file").status_code == 409
    for bad in ["bonjour", "https://evil.com/watch?v=aaaaaaaaaa1", "http://[", "https://youtube.com/@chaine"]:
        assert client.post("/api/jobs", json={"url": bad}).status_code == 422, bad


PLAYLIST = "https://youtube.com/playlist?list=PLxyz"


def ready(client):
    job = wait(client, client.post("/api/jobs", json={"url": PLAYLIST}).json()["id"])
    assert job["status"] == "ready" and job["total"] == 5
    return job, f"/api/jobs/{job['id']}"


def test_range(client):
    job = run(client, url=PLAYLIST, first=2, last=3)
    assert job["status"] == "done"
    assert [t["id"] for t in job["tracks"]] == [V + "2", V + "3"]
    assert (job["first"], job["last"], job["total"]) == (2, 3, 5)
    assert job["filename"] == "Ma playlist (2-3).zip"


def test_format_changed_before_start(client):
    job, url = ready(client)
    client.post(url + "/start", json={"first": 1, "last": 1, "format": "wav"})
    wait(client, job["id"])
    z = zipfile.ZipFile(io.BytesIO(client.get(url + "/file").content))
    assert z.namelist() == ["Été nuit l'aube.wav"]


def test_bad_ranges(client):
    job, url = ready(client)
    for first, last in [(0, 3), (3, 2), (1, 6), (-1, -1)]:
        assert client.post(url + "/start", json={"first": first, "last": last}).status_code == 422
    assert client.post(url + "/start", json={"first": 1, "last": 1}).status_code == 200
    assert client.post(url + "/start", json={"first": 1, "last": 1}).status_code == 409


def test_cancel_before_start(client):
    job, url = ready(client)
    client.delete(url)
    assert client.get(url).json()["status"] == "cancelled"
    assert client.post(url + "/start", json={"first": 1, "last": 1}).status_code == 409


def test_slow_counts_previous_batches(client, monkeypatch):
    monkeypatch.setattr(jobs, "SLOW_ABOVE", 4)
    monkeypatch.setattr(jobs, "SLOW_INTERVAL", 60)
    first = run(client, url=PLAYLIST, first=1, last=3)
    assert first["status"] == "done" and first["slow_minutes"] is None
    job, url = ready(client)
    assert job["fast_left"] == 1
    # Trois musiques déjà prises dans l'heure : le lot suivant est ralenti et annulable aussitôt.
    monkeypatch.setattr(jobs, "CONCURRENCY", 1)
    assert client.post(url + "/start", json={"first": 1, "last": 3}).json()["slow_minutes"] == 3
    time.sleep(1.5)
    assert client.get(url).json()["status"] == "downloading"
    client.delete(url)
    assert wait(client, job["id"])["status"] == "cancelled"
    assert not (jobs.WORK_DIR / job["id"]).exists()


def test_hourly_window(client, monkeypatch):
    now = time.time()
    jobs._recent.extend([now - 4000, now - 3500, now - 10])
    assert jobs.recent_downloads() == 2
    monkeypatch.setattr(jobs, "HOURLY_LIMIT", 3)
    monkeypatch.setattr(jobs, "SLOW_INTERVAL", 1)
    assert jobs._estimate(2) == 2  # il faut attendre que la plus ancienne sorte de l'heure (100 s)


def test_purge(client):
    job = run(client, url=f"https://youtu.be/{V}1")
    jobs.purge(time.time() + jobs.TTL + 1)
    assert client.get(f"/api/jobs/{job['id']}").status_code == 404
    assert not (jobs.WORK_DIR / job["id"]).exists()


def test_links():
    v = "dQw4w9WgXcQ"
    for u in [f"youtube.com/watch?v={v}", f"https://music.youtube.com/watch?v={v}&feature=share", f"https://youtube.com/shorts/{v}",
              f"https://m.youtube.com/watch?v={v}&list=RD{v}&start_radio=1"]:
        assert links.parse(u) == links.Link(v, None)
    assert links.parse(f"https://youtu.be/{v}?list=PLabc") == links.Link(v, "PLabc")
    with pytest.raises(ValueError):
        links.parse("https://youtube.com/playlist?list=RDabc")
    assert audio.safe_filename('AC/DC "live"...') == "AC DC live"
