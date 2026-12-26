import { useEffect, useRef, useState, type SubmitEvent } from "react";
import { ApiError, cancelJob, createJob, fileUrl, getJob, type Format, type Job, type Scope, type Track } from "./api";

const STORE = "pochette-job";
const FORMAT_STORE = "pochette-format";
const FORMATS: { value: Format; name: string; hint: string }[] = [
  { value: "m4a", name: "M4A", hint: "" },
  { value: "wav", name: "WAV", hint: "" },
];
const isActive = (job: Job | null) => job?.status === "resolving" || job?.status === "downloading";

function store(key: string, value: string | null) {
  try {
    if (value) localStorage.setItem(key, value);
    else localStorage.removeItem(key);
  } catch {
    /* navigation privée : rien n'est retenu après un rechargement */
  }
}

function stored(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function save(job: Job) {
  const a = document.createElement("a");
  a.href = fileUrl(job.id);
  a.download = job.filename;
  document.body.append(a);
  a.click();
  a.remove();
}

const megabytes = (n: number) =>
  n < 1e9 ? `${(n / 1e6).toLocaleString("fr", { maximumFractionDigits: 1 })} Mo` : `${(n / 1e9).toLocaleString("fr", { maximumFractionDigits: 1 })} Go`;

export default function App() {
  const [url, setUrl] = useState("");
  const [format, setFormat] = useState<Format>(() => (stored(FORMAT_STORE) === "wav" ? "wav" : "m4a"));
  const [job, setJob] = useState<Job | null>(null);
  const [message, setMessage] = useState("");
  const [choosing, setChoosing] = useState(false);
  const [sending, setSending] = useState(false);
  const watched = useRef<string | null>(null); // travail lancé ou suivi depuis cette page
  const active = isActive(job);

  // Reprise après un rechargement ou un écran verrouillé.
  useEffect(() => {
    const id = stored(STORE);
    if (!id) return;
    getJob(id)
      .then((j) => {
        if (isActive(j)) watched.current = j.id;
        setJob((current) => current ?? j);
      })
      .catch((e: ApiError) => e.status === 404 && store(STORE, null));
  }, []);

  useEffect(() => {
    if (!job || !active) return;
    let stop = false;
    let timer = 0;
    const tick = async () => {
      try {
        const next = await getJob(job.id);
        if (stop) return;
        setMessage("");
        setJob(next);
        if (next.status === "done" && watched.current === next.id) {
          watched.current = null;
          save(next);
        }
        if (!isActive(next)) return;
      } catch (e) {
        if (stop) return;
        setMessage((e as ApiError).message);
        if ((e as ApiError).status === 404) {
          store(STORE, null);
          setJob(null);
          return;
        }
      }
      timer = window.setTimeout(tick, 1000);
    };
    timer = window.setTimeout(tick, 600);
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [job?.id, active]);

  async function submit(scope?: Scope) {
    setMessage("");
    setSending(true);
    try {
      const created = await createJob(url, format, scope);
      watched.current = created.id;
      store(STORE, created.id);
      setJob(created);
      setChoosing(false);
      setUrl("");
    } catch (e) {
      const err = e as ApiError;
      if (err.status === 409) setChoosing(true);
      else setMessage(err.message);
    } finally {
      setSending(false);
    }
  }

  async function cancel() {
    if (!job) return;
    try {
      await cancelJob(job.id);
    } catch (e) {
      setMessage((e as ApiError).message);
    }
  }

  function onSubmit(e: SubmitEvent) {
    e.preventDefault();
    if (url.trim()) submit();
  }

  const blocked = active || sending;

  return (
    <main>
      <form onSubmit={onSubmit}>
        <label htmlFor="url">Colle le lien d’une musique ou d’une playlist YouTube</label>
        <div className="field">
          <input
            id="url"
            type="text"
            inputMode="url"
            autoComplete="off"
            autoCapitalize="off"
            spellCheck={false}
            placeholder="https://www.youtube.com/…"
            value={url}
            disabled={blocked}
            onChange={(e) => {
              setUrl(e.target.value);
              setChoosing(false);
              setMessage("");
            }}
          />
          {!choosing && (
            <button className="primary" disabled={blocked || !url.trim()}>
              Télécharger
            </button>
          )}
        </div>
        <fieldset className="formats" disabled={blocked}>
          <legend>Format audio</legend>
          {FORMATS.map((f) => (
            <label key={f.value}>
              <input
                type="radio"
                name="format"
                value={f.value}
                checked={format === f.value}
                onChange={() => {
                  setFormat(f.value);
                  store(FORMAT_STORE, f.value);
                }}
              />
              <b>{f.name}</b> {f.hint}
            </label>
          ))}
        </fieldset>
        {choosing && (
          <div className="choice" role="group" aria-label="Que veux-tu télécharger ?">
            <p>Cette musique fait partie d’une playlist. Que veux-tu télécharger ?</p>
            <button type="button" className="primary" disabled={blocked} onClick={() => submit("track")}>
              Juste la musique
            </button>
            <button type="button" className="primary" disabled={blocked} onClick={() => submit("playlist")}>
              Toute la playlist
            </button>
          </div>
        )}
        <p className="message" role="alert">
          {message}
        </p>
      </form>

      {job && <Result job={job} onCancel={cancel} />}
    </main>
  );
}

function Result({ job, onCancel }: { job: Job; onCancel: () => void }) {
  const done = job.tracks.filter((t) => t.status === "done").length;
  const failed = job.tracks.filter((t) => t.status === "failed");
  const playlist = job.kind === "playlist";

  let status = "";
  if (job.status === "resolving") status = playlist ? "Lecture de la playlist…" : "Préparation…";
  else if (job.status === "downloading") status = playlist ? `${done + failed.length} sur ${job.tracks.length}` : "Téléchargement…";
  else if (job.status === "done") status = playlist ? `${done} ${done > 1 ? "musiques" : "musique"} en ${job.format.toUpperCase()} dans le ZIP` : `Téléchargée en ${job.format.toUpperCase()}`;
  else if (job.status === "cancelled") status = "Téléchargement annulé";
  else status = job.error ?? "Le téléchargement a échoué";

  return (
    <section>
      <header>
        <div>
          <h1>{job.title || job.tracks[0]?.title || (playlist ? "Playlist" : "Musique")}</h1>
          <p className={job.status === "error" ? "status bad" : "status"} aria-live="polite">
            {status}
          </p>
          {job.status === "downloading" && job.slow_minutes && (
            <p className="note">
              Longue playlist : compte environ {duration(job.slow_minutes)}. Le rythme est ralenti pour que YouTube ne bloque pas
              le serveur. Tu peux fermer la page et revenir plus tard.
            </p>
          )}
        </div>
        {isActive(job) && (
          <button className="quiet" onClick={onCancel}>
            Annuler
          </button>
        )}
        {job.status === "done" && (
          <a className="primary" href={fileUrl(job.id)} download={job.filename}>
            Enregistrer{job.size ? ` (${megabytes(job.size)})` : ""}
          </a>
        )}
      </header>

      {failed.length > 0 && playlist && (
        <div className="failed">
          <h2>{failed.length > 1 ? `${failed.length} musiques non récupérées` : "1 musique non récupérée"}</h2>
          <ul>
            {failed.map((t, i) => (
              <li key={i}>
                <a href={`https://www.youtube.com/watch?v=${t.id}`} target="_blank" rel="noreferrer">
                  {t.title}
                </a>
                <span>{t.error}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {playlist ? (
        <ul className="wall" aria-label="Musiques de la playlist">
          {job.tracks.map((t, i) => (
            <li key={i} title={t.title}>
              <Cover track={t} />
            </li>
          ))}
        </ul>
      ) : (
        job.tracks[0] && job.status !== "error" && (
          <div className="single">
            <Cover track={job.tracks[0]} />
          </div>
        )
      )}
    </section>
  );
}

const duration = (min: number) => (min < 60 ? `${min} minutes` : `${Math.floor(min / 60)} h ${String(min % 60).padStart(2, "0")}`);

const LABEL = { waiting: "en attente", downloading: "en cours", done: "prête", failed: "non récupérée" };

/** La pochette se découvre de bas en haut au fil du téléchargement. */
function Cover({ track }: { track: Track }) {
  const shown = track.status === "done" ? 1 : track.status === "downloading" ? track.progress * 0.9 : 0;
  return (
    <div className={`cover ${track.status}`}>
      <img
        src={`https://i.ytimg.com/vi/${track.id}/mqdefault.jpg`}
        alt={`${track.title}, ${LABEL[track.status]}`}
        loading="lazy"
        style={{ clipPath: `inset(${(1 - shown) * 100}% 0 0 0)` }}
      />
    </div>
  );
}
