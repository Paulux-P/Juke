export type Format = "m4a" | "wav";

export type Track = {
  id: string;
  title: string;
  status: "waiting" | "downloading" | "done" | "failed";
  progress: number;
  error: string | null;
};

export type Job = {
  id: string;
  kind: "track" | "playlist";
  format: Format;
  source_id: string;
  status: "resolving" | "ready" | "downloading" | "done" | "error" | "cancelled";
  title: string;
  error: string | null;
  filename: string;
  size: number | null;
  total: number;
  first: number;
  last: number;
  slow_minutes: number | null;
  slow_interval: number;
  fast_left: number | null;
  tracks: Track[];
};

export type Scope = "track" | "playlist";

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function call(path: string, init?: RequestInit): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(path, init);
  } catch {
    throw new ApiError(0, "Le serveur ne répond pas. Vérifie ta connexion ou ton VPN.");
  }
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    const detail = typeof body?.detail === "string" ? body.detail : `Erreur du serveur (${res.status}).`;
    throw new ApiError(res.status, detail);
  }
  return res;
}

export const createJob = async (url: string, format: Format, scope?: Scope): Promise<Job> =>
  (
    await call("/api/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url, format, scope }),
    })
  ).json();

export const startJob = async (id: string, first: number, last: number, format: Format): Promise<Job> =>
  (
    await call(`/api/jobs/${id}/start`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ first, last, format }),
    })
  ).json();

export const getJob = async (id: string): Promise<Job> => (await call(`/api/jobs/${id}`)).json();
export const cancelJob = (id: string) => call(`/api/jobs/${id}`, { method: "DELETE" });
export const fileUrl = (id: string) => `/api/jobs/${id}/file`;
