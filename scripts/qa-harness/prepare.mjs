// Prepara una COPIA ejecutable del frontend con Firebase sustituido por los stubs (el producto no se toca). Uso:
//   node scripts/qa-harness/prepare.mjs <directorio-de-salida>
// La copia se arranca con `next dev --webpack` (ver README.md). Nada de esto entra al build real.
import { cpSync, existsSync, mkdirSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const frontend = path.resolve(here, "../../frontend");
const out = path.resolve(process.argv[2] ?? "");

if (!process.argv[2] || out === frontend || out.startsWith(`${frontend}${path.sep}`)) {
  throw new Error("Indica un directorio de salida FUERA de frontend/.");
}

rmSync(out, { recursive: true, force: true });
mkdirSync(out, { recursive: true });

for (const item of ["src", "public", "package.json", "tsconfig.json", "postcss.config.mjs"]) {
  cpSync(path.join(frontend, item), path.join(out, item), { recursive: true });
}

const nodeModules = path.join(frontend, "node_modules");

symlinkSync(existsSync(nodeModules) ? nodeModules : path.resolve(frontend, "../node_modules"), path.join(out, "node_modules"), "junction");

const authStub = path.join(here, "firebase-auth-stub.mjs").replaceAll("\\", "/");
const appStub = path.join(here, "firebase-app-stub.mjs").replaceAll("\\", "/");

writeFileSync(
  path.join(out, "next.config.mjs"),
  `export default {
  webpack(config) {
    config.resolve.alias = { ...config.resolve.alias, "firebase/auth": ${JSON.stringify(authStub)}, "firebase/app": ${JSON.stringify(appStub)} };

    return config;
  },
};
`,
);
console.log(`Copia lista en ${out}`);
