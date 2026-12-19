// Envoi d'une page poussée à l'atelier, et traduction de la réponse en message.
import { pushEndpoint } from "./config.js";

export function base64ToBlob(b64, type) {
  const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
  return new Blob([bytes], { type: type || "application/octet-stream" });
}

export function buildPushForm(collected, extensionVersion) {
  const form = new FormData();
  const meta = {
    url: collected.url,
    title: collected.title,
    extension_version: extensionVersion,
    images: collected.images.map((i) => i.src),
  };
  form.append("page", JSON.stringify(meta));
  form.append("html", new Blob([collected.html], { type: "text/html" }), "page.html");
  collected.images.forEach((img, i) => form.append("images", base64ToBlob(img.b64, img.type), `image-${i}`));
  return form;
}

export async function sendPush({ config, collected, extensionVersion, fetchImpl = fetch }) {
  let response;
  try {
    response = await fetchImpl(pushEndpoint(config.baseUrl), {
      method: "POST",
      headers: { "X-Capture-Token": config.token },
      body: buildPushForm(collected, extensionVersion),
      credentials: "omit",
    });
  } catch {
    return { ok: false, kind: "unreachable", text: "Atelier injoignable : la page n'a pas été envoyée." };
  }
  let body = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  return interpretPushResponse(response.status, body, collected.failed || []);
}

// Toute réponse qui n'est pas explicitement un succès est un échec : la personne
// ne doit jamais croire qu'un envoi a réussi alors qu'il a échoué.
export function interpretPushResponse(status, body, failedLocally = []) {
  if ((status === 201 || status === 200) && body && typeof body.page_id === "number") {
    const details = [];
    for (const r of (body.images && body.images.rejected) || []) details.push(`Image n° ${r.index + 1} refusée : ${r.reason}`);
    if (failedLocally.length) details.push(`${failedLocally.length} image(s) illisible(s) depuis la page`);
    return { ok: true, kind: body.created ? "created" : "known", text: body.message || "Page reçue.", details };
  }
  if (status === 401) return { ok: false, kind: "token", text: "Jeton refusé : vérifiez la configuration." };
  const reason = body && typeof body.error === "string" ? body.error : `réponse ${status}`;
  return { ok: false, kind: "error", text: `Échec de l'envoi : ${reason}` };
}
