# Pochette

Télécharge une musique ou une playlist YouTube en M4A, avec le titre, la chaîne et une cover carrée.

## Déployer avec Portainer

1. Crée un repo GitHub nommé `pochette`, puis pousse ces fichiers sur la branche `main`.
2. Onglet **Actions** du repo : attends la fin du workflow « Image Docker ».
3. Rends l'image accessible à ton serveur, au choix :
   - sur GitHub, ouvre le package `pochette` depuis ton profil, puis **Package settings > Change visibility > Public** ;
   - ou garde-la privée et ajoute `ghcr.io` dans **Registries** sur Portainer, avec un token GitHub `read:packages`.
4. Dans Portainer, **Stacks > Add stack > Web editor** : colle `docker-compose.yml`, remplace `TON_PSEUDO`, puis déploie.
5. Ouvre `http://IP_DU_SERVEUR:8095`.

L'app n'a pas de mot de passe : ne l'expose pas sur Internet.

## Mettre à jour

YouTube change souvent, et un vieux yt-dlp finit par ne plus marcher. L'image est reconstruite chaque lundi.
Pour l'installer : ouvre la stack dans Portainer, **Update the stack**, coche **Re-pull image**.

GitHub suspend les workflows planifiés d'un repo public après 60 jours sans activité. Dans ce cas, relance
« Image Docker » à la main depuis l'onglet Actions.

## Réglages (variables d'environnement)

| Variable | Défaut | Rôle |
| --- | --- | --- |
| `CONCURRENCY` | 3 | Musiques téléchargées en même temps |
| `FILE_TTL_MINUTES` | 120 | Durée de conservation des fichiers sur le serveur |
| `SLOW_ABOVE` | 250 | Taille de playlist à partir de laquelle le rythme ralentit |
| `SLOW_INTERVAL_SECONDS` | 12 | Pause entre deux musiques sur ces longues playlists |

YouTube limite les visiteurs sans compte à environ 300 vidéos par heure, d'où ce ralentissement.

## Développer

```sh
cd backend && pip install -r requirements.txt && uvicorn main:app --reload   # ffmpeg et deno requis
cd frontend && npm install && npm run dev
cd backend && pip install pytest httpx && pytest                             # tests, sans accès à YouTube
```
