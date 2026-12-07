/* The simple home's sentences (as the phone's hud/homeData.js). */

export function greeting(h) {
  return h < 5 ? "Good evening" : h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

// The weather's conditions are either a description or a thing that's falling.
const DESCRIBES = /^(clear|mainly clear|partly cloudy|overcast)$/;

/** The weather as one sentence: "It's 25° and overcast in Mumbai." */
export function weatherLine(w) {
  if (w?.temp == null || !Number.isFinite(Number(w.temp))) return "";
  const t = `${Math.round(Number(w.temp))}°`;
  const city = w.location && w.location !== "—" ? w.location.split(",")[0].trim() : "";
  const where = city ? ` in ${city}` : "";
  const c = String(w.condition || "").trim().toLowerCase();
  if (!c || c === "—") return `It's ${t}${where}.`;
  if (DESCRIBES.test(c)) return `It's ${t} and ${c}${where}.`;
  return `It's ${t}${where}, with ${c === "thunderstorm" ? "thunderstorms" : c}.`;
}
