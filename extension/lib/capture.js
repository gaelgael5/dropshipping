// Envoi d'une capture à l'atelier et traduction de sa réponse en message.
import { captureEndpoint } from "./config.js";

export const MAX_PHOTOS = 30;

export function buildCaptureMeta({ pageUrl, extracted, adapter, extensionVersion }) {
  const meta = {
    url: pageUrl,
    extension_version: extensionVersion,
    adapter_name: adapter ? adapter.name : "generique",
    adapter_version: adapter ? adapter.version : extensionVersion,
  };
  if (extracted) {
    Object.assign(meta, extracted.fields);
    meta.missing_fields = extracted.missing;
    meta.raw = extracted.raw;
  }
  return meta;
}

export function base64ToBlob(b64, type) {
  const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
  return new Blob([bytes], { type: type || "application/octet-stream" });
}

export async function sendCapture({ config, meta, photos, fetchImpl = fetch }) {
  const form = new FormData();
  form.append("capture", JSON.stringify(meta));
  for (const p of photos) form.append("photos", base64ToBlob(p.b64, p.type), p.name);
  let response;
  try {
    response = await fetchImpl(captureEndpoint(config.baseUrl), {
      method: "POST",
      headers: { "X-Capture-Token": config.token },
      body: form,
      credentials: "omit",
    });
  } catch {
    return { ok: false, kind: "unreachable", text: "Atelier injoignable : rien n'a été capturé." };
  }
  let body = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  return interpretResponse(response.status, body);
}

// Toute réponse qui n'est pas explicitement un succès est un échec : la personne
// ne doit jamais croire qu'une capture a réussi alors qu'elle a échoué (ticket).
export function interpretResponse(status, body) {
  if (status === 201 && body && body.created === true) {
    return { ok: true, kind: "created", text: "Capture créée.", details: describeDetails(body) };
  }
  if (status === 200 && body && body.created === false) {
    const by = body.first_captured_by ? ` par ${body.first_captured_by}` : "";
    return { ok: true, kind: "known", text: `Article déjà connu, capturé${by}.`, details: [] };
  }
  if (status === 401) {
    return { ok: false, kind: "token", text: "Jeton refusé : vérifiez la configuration." };
  }
  const reason = body && typeof body.error === "string" ? body.error : `réponse ${status}`;
  return { ok: false, kind: "error", text: `Échec de la capture : ${reason}` };
}

function describeDetails(body) {
  const lines = [];
  const photos = body.photos || { accepted: [], rejected: [] };
  if (photos.accepted.length) lines.push(`${photos.accepted.length} photo(s) enregistrée(s)`);
  for (const r of photos.rejected) lines.push(`Photo « ${r.filename} » refusée : ${r.reason}`);
  for (const f of body.ignored_fields || []) lines.push(`Champ « ${f.field} » écarté : ${f.reason}`);
  return lines;
}
