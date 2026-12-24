// V2: comportamiento de las pantallas de planes en Chrome sin interfaz, con el doble sintetico y sin red.
//   node tests/harness/objective-plans/build.mjs <carpeta> && node tests/harness/objective-plans/run.mjs <carpeta> <perfil temporal de Chrome> [filtro]
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";

import { CASES } from "./cases.mjs";
import { launch } from "./cdp.mjs";

const [ui, profile, filter = ""] = process.argv.slice(2);
const results = [];
const page = await launch(profile);

try {
  const base = pathToFileURL(join(resolve(ui), "index.html")).href;

  for (const [id, title, query, script] of CASES.filter(([id]) => id.startsWith(filter))) {
    await page.open(`${base}?${query}`);

    try {
      results.push({ id, title, ok: true, detail: (await page.run(script)) ?? "" });
    } catch (failure) {
      results.push({ id, title, ok: false, detail: failure.message });
    }
  }
} finally {
  page.close();
}

for (const item of results) console.log(`${item.ok ? "OK   " : "FALLA"} ${item.id} · ${item.title}${item.detail ? ` — ${item.detail}` : ""}`);
console.log(`${results.filter((item) => item.ok).length}/${results.length} recorridos`);
process.exitCode = results.every((item) => item.ok) ? 0 : 1;
