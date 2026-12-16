// Ayuda de pruebas: carga un componente .tsx de src/ para renderizarlo a HTML estatico con react-dom/server, sin agregar dependencias.
//
// Node ejecuta .ts pero no JSX, asi que se transpila con el TypeScript del proyecto (devDependency) a node_modules/.cache/ui-tests (ignorado por git), reescribiendo los imports
// del alias "@/" a rutas relativas. Solo para pruebas: nada de esto entra al build.
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import ts from "typescript";

const SRC = fileURLToPath(new URL("../../src/", import.meta.url));
const OUT = fileURLToPath(new URL("../../node_modules/.cache/ui-tests/", import.meta.url));

function sourceOf(specifier) {
  const base = path.join(SRC, specifier.slice(2));

  for (const extension of [".tsx", ".ts"]) {
    if (existsSync(base + extension)) {
      return base + extension;
    }
  }

  throw new Error(`No se encontro el modulo local ${specifier}`);
}

function outputOf(file) {
  return path.join(OUT, path.relative(SRC, file).replace(/\.tsx?$/, ".mjs"));
}

function compile(file, done) {
  if (done.has(file)) {
    return;
  }

  done.add(file);

  const source = readFileSync(file, "utf8");
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  });

  const target = outputOf(file);
  // Node ESM no resuelve "next/link" ni "next/navigation" sin extension (Next los publica como carpetas con CommonJS); se apuntan a su archivo.
  const withNextEntryPoints = outputText.replace(/(from\s+["'])(next\/(?:link|navigation))(["'])/g, "$1$2.js$3");
  const code = withNextEntryPoints.replace(/(from\s+["'])((?:@\/|\.{1,2}\/)[^"']+?)(?:\.ts)?(["'])/g, (_match, open, specifier, close) => {
    // Los modulos puros de lib/ se importan entre si con ruta relativa y extension .ts (Node las ejecuta directo): se resuelven contra el archivo que los importa.
    const dependency = specifier.startsWith("@/") ? sourceOf(specifier) : sourceOf(`@/${path.relative(SRC, path.resolve(path.dirname(file), specifier)).split(path.sep).join("/")}`);

    compile(dependency, done);

    let relative = path.relative(path.dirname(target), outputOf(dependency)).split(path.sep).join("/");

    if (!relative.startsWith(".")) {
      relative = `./${relative}`;
    }

    return `${open}${relative}${close}`;
  });

  mkdirSync(path.dirname(target), { recursive: true });

  // Varios archivos de prueba corren en procesos paralelos y compilan los mismos componentes al mismo cache: si el contenido ya es el mismo no se reescribe, y cuando cambia se escribe a un
  // temporal y se renombra (atomico), para que otro proceso nunca lea un archivo a medias.
  if (existsSync(target) && readFileSync(target, "utf8") === code) {
    return;
  }

  const temporary = `${target}.${process.pid}.tmp`;

  writeFileSync(temporary, code);
  renameSync(temporary, target);
}

// Devuelve el modulo ya transpilado e importable. `specifier` como en el codigo: "@/components/ui/LoadingButton".
export async function loadTsx(specifier) {
  const file = sourceOf(specifier);

  compile(file, new Set());

  return import(`${pathToFileURL(outputOf(file)).href}?v=${Date.now()}`);
}
