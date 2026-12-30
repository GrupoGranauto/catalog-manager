// Cola de miniaturas: pocas descargas a la vez (el almacenamiento limita las conexiones) y una sola por archivo.
export type PhotoResult = { kind: "ready"; url: string } | { kind: "missing" } | { kind: "error" };

const MAX_PARALLEL = 3;
const MAX_CACHED = 200;

const cache = new Map<string, Promise<PhotoResult>>();
const waiting: (() => void)[] = [];
let running = 0;

function next() {
  while (running < MAX_PARALLEL && waiting.length) {
    running += 1;
    waiting.shift()!();
  }
}

async function download(request: () => Promise<Response>): Promise<PhotoResult> {
  try {
    const response = await request();

    if (!response.ok) return { kind: response.status === 404 ? "missing" : "error" };

    return { kind: "ready", url: URL.createObjectURL(await response.blob()) };
  } catch {
    return { kind: "error" };
  }
}

export function loadPhoto(key: string, request: () => Promise<Response>): Promise<PhotoResult> {
  const known = cache.get(key);

  if (known) return known;

  const result = new Promise<PhotoResult>((resolve) => {
    waiting.push(() => {
      download(request).then((value) => {
        running -= 1;
        // Un fallo no se recuerda: la siguiente vez se vuelve a pedir.
        if (value.kind !== "ready") cache.delete(key);
        resolve(value);
        next();
      });
    });
    next();
  });

  cache.set(key, result);

  // La mas antigua sale de la memoria (su blob se libera).
  if (cache.size > MAX_CACHED) {
    const [oldest, promise] = cache.entries().next().value!;

    cache.delete(oldest);
    promise.then((value) => value.kind === "ready" && URL.revokeObjectURL(value.url));
  }

  return result;
}
