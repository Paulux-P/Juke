"""Analyse des liens YouTube. On n'en garde que les identifiants, jamais l'URL brute."""

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
VIDEO_ID = re.compile(r"[\w-]{11}")
LIST_ID = re.compile(r"[\w-]{2,100}")


@dataclass(frozen=True)
class Link:
    video_id: str | None
    playlist_id: str | None


def _is_mix(list_id: str) -> bool:
    # Les mix « radio » (RD...) sont générés à l'infini. RDCLAK = vraies playlists YouTube Music.
    return list_id.startswith("RD") and not list_id.startswith("RDCLAK")


def parse(raw: str) -> Link:
    raw = raw.strip()
    if "://" not in raw:
        raw = "https://" + raw
    try:
        url = urlparse(raw)
        host = (url.hostname or "").lower()
    except ValueError:
        raise ValueError("Ce lien n'est pas valide.") from None

    query = parse_qs(url.query)
    parts = [p for p in url.path.split("/") if p]
    video = query.get("v", [None])[0]
    playlist = query.get("list", [None])[0]

    if host in ("youtu.be", "www.youtu.be"):
        video = parts[0] if parts else None
    elif host in HOSTS:
        if len(parts) == 2 and parts[0] in ("shorts", "live", "embed"):
            video = parts[1]
    else:
        raise ValueError("Ce n'est pas un lien YouTube.")

    if video and not VIDEO_ID.fullmatch(video):
        video = None
    if playlist and not LIST_ID.fullmatch(playlist):
        playlist = None
    if playlist and _is_mix(playlist):
        if not video:
            raise ValueError("Les mix automatiques de YouTube n'ont pas de fin : colle plutôt le lien d'une playlist.")
        playlist = None
    if not video and not playlist:
        raise ValueError("Ce lien ne mène ni à une vidéo ni à une playlist.")
    return Link(video, playlist)
