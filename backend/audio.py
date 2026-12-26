"""Téléchargement d'une vidéo et fabrication du M4A ou du WAV (titre, auteur, cover carrée)."""

import re
import subprocess
from pathlib import Path
from typing import Callable

import yt_dlp
from mutagen.id3 import APIC, TIT2, TPE1
from mutagen.wave import WAVE

# Carré centré. Les miniatures 4:3 de YouTube ont des bandes noires en haut et en bas :
# on les retire en se limitant à la hauteur utile (16:9).
_SIDE = "if(lt(abs(iw/ih-4/3),0.02),iw*9/16,min(iw,ih))"
CROP = f"crop=w='{_SIDE}':h='{_SIDE}'"


class TrackError(Exception):
    """Erreur affichable telle quelle à l'utilisateur."""


class Cancelled(Exception):
    pass


class _Quiet:
    def debug(self, msg): ...
    def info(self, msg): ...
    def warning(self, msg): print(f"[yt-dlp] {msg}", flush=True)
    def error(self, msg): print(f"[yt-dlp] {msg}", flush=True)


BASE_OPTS = {
    "quiet": True,
    "no_warnings": False,
    "noprogress": True,
    "logger": _Quiet(),
    "cachedir": False,
    "socket_timeout": 20,
    "retries": 3,
}

_MESSAGES = [
    ("not a bot", "YouTube bloque temporairement ce serveur, réessaie plus tard"),
    ("try again later", "Limite de téléchargement YouTube atteinte, réessaie dans une heure"),
    ("429", "Limite de téléchargement YouTube atteinte, réessaie dans une heure"),
    ("confirm your age", "Vidéo soumise à une limite d'âge"),
    ("private", "Vidéo ou playlist privée"),
    ("members", "Vidéo réservée aux membres de la chaîne"),
    ("country", "Vidéo bloquée en France"),
    ("copyright", "Vidéo bloquée pour droits d'auteur"),
    ("removed", "Vidéo supprimée"),
    ("terminated", "Chaîne supprimée"),
    ("does not exist", "Playlist introuvable"),
    ("unavailable", "Vidéo indisponible"),
    ("not available", "Vidéo indisponible"),
]


def explain(exc: Exception) -> str:
    if isinstance(exc, TrackError):
        return str(exc)
    text = re.sub(r"\x1b\[[0-9;]*m", "", str(exc))
    low = text.lower()
    for needle, message in _MESSAGES:
        if needle in low:
            return message
    text = re.sub(r"^ERROR:\s*(\[[^\]]+\]\s*[\w-]+:\s*)?", "", text)
    return text.split("\n")[0][:200] or "Erreur inconnue"


def safe_filename(name: str) -> str:
    """Nom valable sur Windows, macOS, Linux, Android et iOS."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    # Limite en octets : 255 maximum sous Linux/Android.
    name = name.encode()[:180].decode(errors="ignore").strip(" .")
    if re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", name):
        name += "_"
    return name or "Sans titre"


def list_playlist(playlist_id: str) -> tuple[str, list[tuple[str, str]]]:
    opts = BASE_OPTS | {"extract_flat": "in_playlist", "skip_download": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"https://www.youtube.com/playlist?list={playlist_id}", download=False)
    entries = [(e["id"], e.get("title") or e["id"]) for e in info.get("entries") or [] if e and e.get("id")]
    if not entries:
        raise TrackError("Cette playlist est vide ou privée")
    return info.get("title") or "Playlist", entries


def fetch(video_id: str, folder: Path, fmt: str, on_info: Callable[[str], None],
          on_progress: Callable[[float], None], is_cancelled: Callable[[], bool]) -> Path:
    """Télécharge une vidéo dans `folder` et renvoie le fichier final."""
    selector, build = FORMATS[fmt]
    live = False

    def hook(d):
        if is_cancelled():
            raise Cancelled
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        if total:
            on_progress(min(d.get("downloaded_bytes", 0) / total, 1))

    def refuse_live(info, *, incomplete=False):
        nonlocal live
        live = info.get("live_status") in ("is_live", "is_upcoming") or bool(info.get("is_live"))
        if live:
            return "live"
        if info.get("title"):
            on_info(info["title"])
        return None

    opts = BASE_OPTS | {
        "format": selector,
        "noplaylist": True,
        "writethumbnail": True,
        "outtmpl": {"default": str(folder / "src.%(ext)s"), "thumbnail": str(folder / "thumb.%(ext)s")},
        "progress_hooks": [hook],
        "match_filter": refuse_live,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=True)

    if live:
        raise TrackError("Direct en cours ou à venir, impossible à télécharger")
    if is_cancelled():
        raise Cancelled
    source = next(folder.glob("src.*"), None)
    if not source:
        raise TrackError("YouTube n'a fourni aucun fichier audio")

    title = info.get("title") or video_id
    author = info.get("channel") or info.get("uploader") or ""
    out = folder / f"out.{fmt}"
    build(source, next(folder.glob("thumb.*"), None), out, title, author)
    source.unlink()
    return out


def _run(*cmd: str) -> str:
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if res.returncode != 0:
        print(f"[{cmd[0]}] {res.stderr}", flush=True)
        raise TrackError("La conversion du fichier audio a échoué")
    return res.stdout.strip()


def _codec(source: Path) -> str:
    return _run("ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_name",
                "-of", "csv=p=0", str(source))


FFMPEG = ("ffmpeg", "-nostdin", "-v", "error", "-y")


def _build_m4a(source: Path, thumb: Path | None, out: Path, title: str, author: str) -> None:
    cmd = [*FFMPEG, "-i", str(source)]
    if thumb:
        cmd += ["-i", str(thumb)]
    cmd += ["-map", "0:a:0"]
    if thumb:
        cmd += ["-map", "1:v:0", "-vf", CROP, "-c:v", "mjpeg", "-q:v", "2", "-pix_fmt", "yuvj420p",
                "-frames:v", "1", "-disposition:v:0", "attached_pic"]
    # L'AAC de YouTube est copié tel quel ; on ne réencode que si YouTube n'a pas fourni d'AAC.
    cmd += ["-c:a", "copy"] if _codec(source) == "aac" else ["-c:a", "aac", "-b:a", "192k"]
    cmd += ["-map_metadata", "-1", "-map_chapters", "-1",
            "-metadata", f"title={title}", "-metadata", f"artist={author}",
            "-movflags", "+faststart", str(out)]
    _run(*cmd)


def _build_wav(source: Path, thumb: Path | None, out: Path, title: str, author: str) -> None:
    # PCM 16 bits / 44,1 kHz stéréo : la variante du WAV la mieux acceptée par les platines.
    # bitexact évite les blocs de texte avant le son, que certains lecteurs anciens gèrent mal.
    _run(*FFMPEG, "-i", str(source), "-map", "0:a:0", "-map_metadata", "-1", "-map_chapters", "-1",
         "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2", "-fflags", "+bitexact", "-flags:a", "+bitexact", str(out))

    # Le WAV n'a pas de champ « cover » : on ajoute un bloc ID3 (comme en MP3) à la fin du fichier.
    wav = WAVE(out)
    wav.add_tags()
    wav.tags.add(TIT2(encoding=1, text=title))
    wav.tags.add(TPE1(encoding=1, text=author))
    if thumb:
        cover = out.with_name("cover.jpg")
        _run(*FFMPEG, "-i", str(thumb), "-vf", CROP, "-q:v", "2", "-pix_fmt", "yuvj420p", "-frames:v", "1", str(cover))
        wav.tags.add(APIC(encoding=0, mime="image/jpeg", type=3, desc="", data=cover.read_bytes()))
    wav.save(v2_version=3)


# Pour ajouter un format : son extension, le flux YouTube à demander et la fonction qui le fabrique.
FORMATS = {
    "m4a": ("bestaudio[ext=m4a]/bestaudio/best", _build_m4a),
    "wav": ("bestaudio/best", _build_wav),
}
