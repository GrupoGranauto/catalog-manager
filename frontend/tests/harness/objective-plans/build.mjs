// Empaqueta la pagina de evidencia visual a un HTML abrible como archivo: sin servidor, sin red y sin tocar la aplicacion.
//   node tests/harness/objective-plans/build.mjs <carpeta de salida> [woff2 de Maven Pro ...]
// TypeScript se transpila a CommonJS con un cargador minimo; el CSS sale de globals.css con el Tailwind del proyecto.
import { copyFileSync, existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { basename, dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "../../..");
const require = createRequire(join(root, "package.json"));
const ts = require("typescript");
const postcss = require("postcss");
const tailwind = require("@tailwindcss/postcss");
const [out, ...fonts] = process.argv.slice(2);

if (!out) throw new Error("Indica la carpeta de salida.");

mkdirSync(out, { recursive: true });

// Lo que la evidencia no usa de verdad.
const STUBS = {
  "next/link": "module.exports={__esModule:true,default:(p)=>require('react').createElement('a',p),useLinkStatus:()=>({pending:false})}",
  "next/navigation": "module.exports={useRouter:()=>({push(u){(window.__pushed=window.__pushed||[]).push(u)},refresh(){},back(){}}),usePathname:()=>'/',useSearchParams:()=>new URLSearchParams(),useParams:()=>({}),notFound(){}}",
  "@/lib/authFetch": "module.exports={authFetch:async(u,i)=>{if(window.__fetch)return window.__fetch(u,i);throw new Error('Sin red')}}",
  // Las pantallas reales (PlanPages) toman la sesion y el puerto de la pagina: nunca hay Firebase ni API.
  "@/context/AuthContext": "module.exports={useAuth:()=>({appUser:window.__user})}",
  "@/lib/objectivePlanApi":
    "class PlanApiError extends Error{constructor(code,message,status){super(message);this.code=code;this.status=status}}module.exports={PlanApiError,objectivePlansApi:new Proxy({},{get:(_,k)=>window.__port[k]})}",
};
const modules = new Map();
const file = (base) => [base, `${base}.ts`, `${base}.tsx`, `${base}.js`, join(base, "index.ts")].find((path) => existsSync(path) && statSync(path).isFile());

function add(request, from) {
  let id;

  // V2.10: el formulario de alta de la base, para compararlo con el de la copia (sin BASE_FORM se usa el actual).
  if (request === "harness:base-form") id = resolve(process.env.BASE_FORM ?? join(root, "src/components/NewCatalogForm.tsx"));
  else if (request in STUBS) id = request;
  else if (request.startsWith("@/")) id = file(join(root, "src", request.slice(2)));
  else if (request.startsWith(".")) id = file(resolve(dirname(from), request));
  else id = require.resolve(request, { paths: [from.startsWith(root) ? dirname(from) : root] });

  if (!id) throw new Error(`No se encontro ${request} desde ${from}`);
  if (modules.has(id)) return id;

  modules.set(id, null);
  let code = STUBS[id] ?? readFileSync(id, "utf8");

  if (/\.tsx?$/.test(id)) {
    code = ts.transpileModule(code, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true } }).outputText;
  }

  const deps = {};

  for (const match of code.matchAll(/\brequire\(\s*["']([^"']+)["']\s*\)/g)) deps[match[1]] = add(match[1], id in STUBS ? join(root, "src", "x") : id);

  modules.set(id, { code, deps });

  return id;
}

const entry = add(join(root, "tests/harness/objective-plans/entry.tsx"), join(root, "x"));
const ids = [...modules.keys()];
const bundle = `const process={env:{NODE_ENV:"production"}};const M=[${ids
  .map((id) => {
    const { code, deps } = modules.get(id);
    const map = Object.fromEntries(Object.entries(deps).map(([name, dep]) => [name, ids.indexOf(dep)]));

    return `[function(module,exports,require){\n${code}\n},${JSON.stringify(map)}]`;
  })
  .join(",")}];const C={};function load(i){if(C[i])return C[i].exports;const m=C[i]={exports:{}};M[i][0](m,m.exports,(n)=>load(M[i][1][n]));return m.exports}load(${ids.indexOf(entry)});`;

writeFileSync(join(out, "bundle.js"), bundle);

const globals = join(root, "src/app/globals.css");
const css = await postcss([tailwind({ base: root })]).process(readFileSync(globals, "utf8"), { from: globals });
const faces = fonts.map((font) => {
  copyFileSync(font, join(out, basename(font)));

  return `@font-face{font-family:"Maven Pro Local";src:url("./${basename(font)}") format("woff2");font-weight:400 900}`;
});

writeFileSync(join(out, "styles.css"), `${css.css}\n${faces.join("\n")}\n:root{--font-maven:"Maven Pro Local"}`);
writeFileSync(
  join(out, "index.html"),
  '<!doctype html><html lang="es" data-theme="light"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Planes de objetivos · evidencia sintética</title>' +
    '<link rel="stylesheet" href="styles.css"></head><body><div id="root"></div><script src="bundle.js"></script></body></html>',
);
console.log(`${ids.length} modulos en ${out}`);
