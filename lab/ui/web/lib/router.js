// Hash routes, the same addresses as before (links and bookmarks keep working).
import { useEffect, useState } from "./html.js";

const ROUTES = [
  [/^#\/?$/, () => ({ name: "experiments" })],
  [/^#\/experiments$/, () => ({ name: "experiments" })],
  [/^#\/experiments\/(exp-[a-z0-9]+)$/, (m) => ({ name: "experiment", id: m[1] })],
  [/^#\/runs\/([a-z0-9-]+)$/, (m) => ({ name: "run", id: m[1] })],
  [/^#\/new$/, () => ({ name: "new" })],
  [/^#\/new\/(exp-[a-z0-9]+)$/, (m) => ({ name: "new", cloneOf: m[1] })],
  [/^#\/new\/yaml\/(exp-[a-z0-9]+)$/, (m) => ({ name: "new", yamlOf: m[1] })],
  [/^#\/new\/plan\/([a-z0-9-]+)$/, (m) => ({ name: "new", planOf: m[1] })],
  [/^#\/plan$/, () => ({ name: "plan" })],
  [/^#\/plan\/([a-z0-9-]+)$/, (m) => ({ name: "plan", reviseOf: m[1] })],
  [/^#\/compare$/, () => ({ name: "compare" })],
  [/^#\/settings$/, () => ({ name: "settings" })],
  [/^#\/workers$/, () => ({ name: "workers" })],
];

export function parse(hash) {
  for (const [pattern, make] of ROUTES) {
    const m = (hash || "#/").match(pattern);
    if (m) return { ...make(m), hash };
  }
  return { name: "missing", hash };
}

export function useRoute() {
  const [hash, setHash] = useState(location.hash || "#/");
  useEffect(() => {
    const on = () => { setHash(location.hash || "#/"); window.scrollTo(0, 0); };
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return parse(hash);
}

export const go = (hash) => { location.hash = hash; };
