// PHASE-4A / E2-4: reglas del alta con Idempotency-Key. Backend, almacenamiento, reloj y espera simulados.
import assert from "node:assert/strict";
import test from "node:test";

import { fakeBackend, json, memoryStorage, sharedLock } from "./helpers/idempotencyBackend.mjs";
import { loadTsx } from "./helpers/loadTsx.mjs";

const lib = await loadTsx("@/lib/recordOperation");
const { createRecordOperation, storageKey, canonicalContent, operationNotice, POLL_DELAYS_MS, MAX_SENDS, KEY_TTL_MS, MSG_NO_STORAGE, AUTO_CLOSE_AFTER_MS, MAX_AUTO_ATTEMPTS, KEY_HORIZON_MS } = lib;

const SCOPE = { userId: "user-1", organizationId: "org-1", catalogId: "cat-1" };
const BODY = { NOMBRE: "Persona Sintetica", CORREO: "sintetico@ejemplo.test", NOMINA: "NOM-QZX-7731" };
const OTHER = { NOMBRE: "Otra Persona", CORREO: "otra@ejemplo.test", NOMINA: "NOM-QZX-1002" };

// Un "navegador": backend + almacenamiento + candado compartidos; cada `tab()` es una pestana o una recarga.
function world() {
  const clock = { now: Date.UTC(2026, 10, 30, 12) };
  const server = { offset: 0 };
  const backend = fakeBackend({ now: () => clock.now + server.offset });
  const storage = memoryStorage();
  const lock = sharedLock();

  const tab = (options = {}) => {
    const sleeps = [];
    const views = [];
    // Temporizador MANUAL del cierre automatico.
    const timers = [];
    const operation = createRecordOperation({
      scope: options.scope ?? SCOPE,
      apiUrl: "https://api.invalid",
      fetch: options.fetch ?? backend.fetch,
      storage: options.storage === undefined ? storage : options.storage,
      lock,
      now: () => clock.now,
      sleep: async (ms, signal) => {
        sleeps.push(ms);
        await options.onSleep?.(sleeps.length, signal);
      },
      onChange: (view) => views.push(view),
      admitsNew: options.admitsNew,
      schedule: (ms, task) => {
        const timer = { ms, task, cancelled: false };

        timers.push(timer);

        return () => (timer.cancelled = true);
      },
    });
    const armed = () => timers.filter((timer) => !timer.cancelled && !timer.fired);
    // Vence el temporizador pendiente (avanzando el reloj) y espera a que termine lo que dispare.
    const fire = async () => {
      const [timer] = armed();

      assert.ok(timer, "no hay cierre programado");
      timer.fired = true;
      clock.now += timer.ms;
      timer.task();

      for (let i = 0; i < 200; i += 1) {
        await new Promise((resolve) => setImmediate(resolve));
      }
    };

    return { operation, sleeps, views, armed, fire };
  };

  return { clock, server, backend, storage, tab };
}

test("alta correcta: clave con el formato del contrato, guardada ANTES de enviar y olvidada al terminar; la siguiente captura usa otra", async () => {
  const { backend, storage, tab, clock } = world();
  let storedBeforeSend;
  const first = tab({
    fetch: (url, init) => {
      storedBeforeSend ??= storage.entries()[0];
      return backend.fetch(url, init);
    },
  });

  const outcome = await first.operation.submit(BODY);
  const [key] = backend.keys();

  assert.deepEqual(outcome, { kind: "succeeded", registroId: "reg-1", recovered: false });
  assert.match(key, /^\d{13}\.[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  assert.equal(Number(key.split(".")[0]), clock.now);
  assert.equal(storedBeforeSend.key, key);
  assert.equal(storedBeforeSend.state, "unresolved");

  first.operation.complete();
  assert.equal(storage.names().length, 0);

  await tab().operation.submit(BODY);
  assert.equal(backend.keys().length, 2);
  assert.equal(backend.rows.length, 2);
});

test("en el navegador no se guarda nada derivado de los valores: ni valores ni huella, en ningun estado", async () => {
  const { backend, storage, tab } = world();
  const snapshots = [];
  const record = () => snapshots.push(storage.dump());

  backend.postFaults.push("never-arrives");

  const { operation } = tab({ onSleep: record });

  await operation.submit(BODY);
  record();
  await operation.submit(BODY);
  record();

  for (const dump of snapshots) {
    for (const value of Object.entries(BODY).flat()) {
      assert.ok(!dump.includes(value), `no debe guardarse ${value}`);
    }

    assert.doesNotMatch(dump, /[0-9a-f]{32}/, "no debe guardarse ningun resumen criptografico");
  }

  assert.deepEqual(Object.keys(storage.entries()[0]).sort(), ["audited", "createdAt", "key", "lastSentAt", "registroId", "sends", "state", "v"]);
});

test("la comparacion en memoria no depende del orden de los campos y distingue contenidos", () => {
  assert.equal(canonicalContent({ A: 1, B: "x" }), canonicalContent({ B: "x", A: 1 }));
  assert.notEqual(canonicalContent({ A: 1, B: "x" }), canonicalContent({ A: 1, B: "y" }));
  assert.notEqual(canonicalContent({ A: 1 }), canonicalContent({ A: "1" }));
});

test("la operacion se aisla por usuario, organizacion y catalogo", async () => {
  const { backend, storage, tab } = world();
  const scopes = [SCOPE, { ...SCOPE, userId: "user-2" }, { ...SCOPE, organizationId: "org-2" }, { ...SCOPE, catalogId: "cat-2" }];

  assert.equal(new Set(scopes.map(storageKey)).size, 4);
  assert.notEqual(storageKey({ userId: "a:b", organizationId: "c", catalogId: "d" }), storageKey({ userId: "a", organizationId: "b:c", catalogId: "d" }));

  backend.postFaults.push("never-arrives");
  await tab({ scope: scopes[0] }).operation.submit(BODY);

  for (const scope of scopes.slice(1)) {
    assert.deepEqual(await tab({ scope }).operation.recover(), { kind: "idle" });
    assert.equal((await tab({ scope }).operation.submit(OTHER)).kind, "succeeded");
  }

  assert.equal(backend.keys().length, 4);
  assert.ok(storage.names().includes(storageKey(scopes[0])));
});

test("doble clic: mientras hay un envio en curso el segundo se ignora", async () => {
  const { backend, tab } = world();
  const { operation } = tab();

  const [first, second] = await Promise.all([operation.submit(BODY), operation.submit(BODY)]);

  assert.equal(first.kind, "succeeded");
  assert.equal(second.kind, "busy");
  assert.equal(backend.posts().length, 1);
});

test("dos pestanas a la vez con el mismo contenido: una sola clave y un solo registro", async () => {
  const { backend, tab } = world();

  backend.outcomes.push("running");

  const finishOnSleep = () => {
    const [key] = backend.keys();

    if (backend.jobs.get(key)?.state === "running") {
      backend.finish(key);
    }
  };
  const results = await Promise.all([tab({ onSleep: finishOnSleep }).operation.submit(BODY), tab({ onSleep: finishOnSleep }).operation.submit(BODY)]);

  assert.equal(backend.keys().length, 1);
  assert.equal(backend.rows.length, 1);
  assert.deepEqual([...new Set(results.map((result) => result.registroId))], ["reg-1"]);
});

test("dos pestanas a la vez con contenido distinto: la segunda no envia nada", async () => {
  const { backend, tab } = world();
  const results = await Promise.all([tab().operation.submit(BODY), tab().operation.submit(OTHER)]);

  // La primera deja el exito guardado hasta completar el flujo; la segunda puede verlo como pendiente o ya guardado, nunca enviar.
  assert.equal(results[0].kind, "succeeded");
  assert.ok(["mismatch", "pending", "succeeded"].includes(results[1].kind));
  assert.ok(results[1].kind !== "succeeded" || results[1].recovered);
  assert.equal(backend.posts().length, 1);
  assert.equal(backend.rows.length, 1);
});

test("respuesta perdida: se confirma consultando, sin reenviar", async () => {
  const { backend, tab } = world();

  backend.postFaults.push("lose-response");

  const outcome = await tab().operation.submit(BODY);

  assert.deepEqual(outcome, { kind: "succeeded", registroId: "reg-1", recovered: false });
  assert.equal(backend.posts().length, 1);
  assert.equal(backend.rows.length, 1);
});

test("not_found: consultas progresivas y limitadas, nunca otra clave; el reintento y la llegada tardia dejan UN registro", async () => {
  const { backend, tab } = world();

  backend.postFaults.push("never-arrives");

  const { operation, sleeps } = tab();
  const outcome = await operation.submit(BODY);

  assert.deepEqual(outcome, { kind: "pending", reason: "not_found" });
  assert.deepEqual(sleeps, POLL_DELAYS_MS);
  assert.equal(backend.statuses().length, POLL_DELAYS_MS.length);
  assert.equal(backend.posts().length, 1);
  assert.equal(operation.view.locked, true);

  const retry = await operation.submit(BODY);

  assert.equal(retry.kind, "succeeded");
  assert.equal(backend.keys().length, 1);
  // Antes de reenviar se consulto el estado.
  assert.equal(backend.requests.at(-2).method, "GET");

  await backend.deliverLate()[0];
  assert.equal(backend.rows.length, 1);
});

test("reintentos acotados: tras el limite se pide revisar la lista, sin mas envios ni clave nueva", async () => {
  const { backend, storage, tab } = world();

  backend.postFaults.push(...Array(MAX_SENDS).fill("never-arrives"));

  const { operation } = tab();
  const outcomes = [];

  for (let i = 0; i < MAX_SENDS + 2; i += 1) {
    outcomes.push(await operation.submit(BODY));
  }

  assert.equal(backend.posts().length, MAX_SENDS);
  assert.equal(backend.keys().length, 1);
  assert.deepEqual(outcomes.slice(MAX_SENDS - 1), Array(3).fill({ kind: "review", reason: "limit" }));
  assert.equal(storage.entries()[0].state, "review");
  assert.equal((await tab().operation.submit(OTHER)).kind, "review");
  assert.equal(backend.posts().length, MAX_SENDS);

  // Comprobar sigue permitido: si el envio demorado llega, se reconoce.
  await backend.deliverLate()[0];
  assert.equal((await tab().operation.recover()).kind, "succeeded");
  assert.equal(backend.rows.length, 1);
});

test("job cancelado o vencido (503 permanente): espera limitada y misma clave hasta pedir revision", async () => {
  const { backend, tab } = world();

  backend.outcomes.push("stopped");

  const { operation } = tab();

  assert.deepEqual(await operation.submit(BODY), { kind: "pending", reason: "unknown" });
  assert.equal(backend.statuses().length, POLL_DELAYS_MS.length);

  let last;

  for (let i = 0; i < MAX_SENDS; i += 1) {
    last = await operation.submit(BODY);
  }

  assert.deepEqual(last, { kind: "review", reason: "limit" });
  assert.equal(backend.posts().length, MAX_SENDS);
  assert.equal(backend.keys().length, 1);
  assert.equal(backend.rows.length, 0);
  assert.deepEqual(await tab().operation.recover(), { kind: "review", reason: "limit" });
});

test("202: espera progresiva que respeta Retry-After, termina cuando el job acaba", async () => {
  const { backend, tab } = world();

  backend.outcomes.push("running");

  const { operation, sleeps } = tab({
    onSleep: (count) => {
      if (count === 3) {
        backend.finish(backend.keys()[0]);
      }
    },
  });
  const outcome = await operation.submit(BODY);

  assert.equal(outcome.kind, "succeeded");
  assert.deepEqual(sleeps, [3000, 2000, 3000]);
  assert.equal(backend.posts().length, 1);
});

test("202 que no termina: queda pendiente tras un numero fijo de consultas, sin polling infinito", async () => {
  const { backend, tab } = world();

  backend.outcomes.push("running");

  const { operation, sleeps } = tab();

  assert.deepEqual(await operation.submit(BODY), { kind: "pending", reason: "in_progress" });
  assert.equal(sleeps.length, POLL_DELAYS_MS.length);
  assert.equal(backend.statuses().length, POLL_DELAYS_MS.length);
});

test("200 sin registro_id: se confirma consultando", async () => {
  const { backend, tab } = world();
  const { operation } = tab({
    fetch: async (url, init) => {
      const response = await backend.fetch(url, init);

      return init.method === "POST" ? json({ status: "ok" }) : response;
    },
  });

  assert.equal((await operation.submit(BODY)).registroId, "reg-1");
});

// --- recarga y recuperacion ----------------------------------------------------------------------------------------------------------

test("recarga tras un exito no visto: se recupera sin enviar y Guardar no crea otro hasta que la persona lo reconoce", async () => {
  const { backend, tab } = world();

  backend.postFaults.push("lose-response");
  backend.statusFaults.push(...Array(POLL_DELAYS_MS.length).fill("offline"));
  assert.deepEqual(await tab().operation.submit(BODY), { kind: "pending", reason: "unreachable" });

  const reloaded = tab();

  assert.deepEqual(await reloaded.operation.recover(), { kind: "succeeded", registroId: "reg-1", recovered: true });
  assert.equal((await reloaded.operation.submit(BODY)).recovered, true);
  // El aviso sobrevive a otra recarga.
  assert.equal((await tab().operation.recover()).recovered, true);
  assert.equal(backend.posts().length, 1);

  // La persona ya vio que se guardo (Cancelar): solo entonces la siguiente captura usa otra clave.
  reloaded.operation.complete();
  assert.equal((await reloaded.operation.submit(BODY)).recovered, false);
  assert.equal(backend.rows.length, 2);
});

test("recarga con el job en curso: se espera su final sin reenviar", async () => {
  const { backend, tab } = world();

  backend.outcomes.push("running");
  await tab().operation.submit(BODY);

  const reloaded = tab({ onSleep: () => backend.finish(backend.keys()[0]) });

  assert.equal((await reloaded.operation.recover()).kind, "succeeded");
  assert.equal(backend.posts().length, 1);
  assert.equal(backend.rows.length, 1);
});

test("recarga sin confirmacion: no se puede comprobar el contenido, asi que no se envia nada (ni igual ni distinto) ni nace otra clave", async () => {
  const { backend, storage, tab } = world();

  backend.postFaults.push("never-arrives");
  await tab().operation.submit(BODY);

  const [{ key }] = storage.entries();
  const reloaded = tab();

  assert.deepEqual(await reloaded.operation.recover(), { kind: "pending", reason: "not_found" });
  assert.equal(reloaded.operation.view.locked, false);

  for (const body of [BODY, OTHER, BODY]) {
    assert.deepEqual(await reloaded.operation.submit(body), { kind: "pending", reason: "unverified" });
  }

  assert.equal(backend.posts().length, 1);
  assert.equal(storage.entries()[0].key, key);

  // El envio demorado llega: queda UN registro y se reconoce.
  await backend.deliverLate()[0];
  assert.equal((await tab().operation.recover()).kind, "succeeded");
  assert.equal(backend.rows.length, 1);
});

test("recarga con el envio aun en vuelo: la clave ya estaba guardada y no sale un segundo envio sin poder comprobarlo", async () => {
  const { backend, storage, tab } = world();
  let release;
  // Solo el envio queda en vuelo; las consultas posteriores responden.
  const hanging = tab({ fetch: (url, init) => (init.method === "POST" ? new Promise((_resolve, reject) => (release = reject)) : backend.fetch(url, init)) });
  const abandoned = hanging.operation.submit(BODY);

  while (!release) {
    await new Promise((resolve) => setImmediate(resolve));
  }

  const [{ key }] = storage.entries();

  assert.deepEqual(await tab().operation.submit(BODY), { kind: "pending", reason: "unverified" });
  assert.equal(backend.posts().length, 0);
  assert.equal(storage.entries()[0].key, key);

  release(new Error("pagina cerrada"));
  await abandoned;
});

// --- cuando nace (o no) una clave nueva ------------------------------------------------------------------------------------------------

test("fallo confirmado: no nace otra clave; en la misma pagina el contenido distinto no sale y el mismo reutiliza la clave", async () => {
  const { backend, tab } = world();

  backend.outcomes.push("fail");

  const { operation } = tab();

  assert.deepEqual(await operation.submit(BODY), { kind: "failed" });
  assert.equal(operation.view.locked, true);
  assert.deepEqual(await operation.submit(OTHER), { kind: "mismatch" });
  assert.equal(backend.posts().length, 1);
  assert.equal((await operation.submit(BODY)).kind, "succeeded");
  assert.equal(backend.keys().length, 1);
  assert.equal(backend.rows.length, 1);
});

test("fallo confirmado tras recargar: el servidor rechaza otro contenido sin guardar y acepta el original con la misma clave", async () => {
  const { backend, tab } = world();

  backend.outcomes.push("fail");
  await tab().operation.submit(BODY);

  const reloaded = tab();

  assert.deepEqual(await reloaded.operation.submit(OTHER), { kind: "mismatch" });
  assert.equal(reloaded.operation.view.locked, false);
  assert.equal(backend.rows.length, 0);

  const outcome = await reloaded.operation.submit(BODY);

  assert.equal(outcome.kind, "succeeded");
  assert.equal(backend.keys().length, 1);
  assert.equal(backend.rows.length, 1);
});

test("el envio anterior demorado que llega despues del fallo confirmado no puede producir un segundo registro", async () => {
  const { backend, tab } = world();

  backend.outcomes.push("fail");

  const { operation } = tab();

  await operation.submit(BODY);

  const [original] = backend.posts();

  // La copia demorada avanza el intento y guarda; despues la persona intenta con otros datos y con los mismos.
  await backend.replay(original);
  assert.equal(backend.rows.length, 1);
  await operation.submit(OTHER);
  assert.equal((await operation.submit(BODY)).kind, "succeeded");
  assert.equal(backend.keys().length, 1);
  assert.equal(backend.rows.length, 1);
});

test("fallo confirmado que despues resulta exitoso: tras recargar, otro contenido NO se envia y se avisa del guardado", async () => {
  const { backend, tab } = world();

  backend.outcomes.push("fail");
  await tab().operation.submit(BODY);
  backend.finish(backend.keys()[0]);

  assert.deepEqual(await tab().operation.submit(OTHER), { kind: "succeeded", registroId: "reg-1", recovered: true });
  assert.equal(backend.posts().length, 1);
  assert.equal(backend.rows.length, 1);
});

test("fallo confirmado sin poder consultar el estado: no se reenvia", async () => {
  const { backend, tab } = world();

  backend.outcomes.push("fail");

  const { operation } = tab();

  await operation.submit(BODY);

  for (const fault of ["offline", json({ detail: "x" }, 502), json({ detail: "x" }, 403)]) {
    backend.statusFaults.push(fault);
    assert.equal((await operation.submit(BODY)).kind, "pending");
  }

  assert.equal(backend.posts().length, 1);
});

test("intentos agotados (cinco fallos confirmados): la clave ya no puede escribir; se libera y solo un nuevo Guardar crea otra", async () => {
  const { backend, storage, tab } = world();

  backend.outcomes.push(...Array(5).fill("fail"));

  const { operation } = tab();

  for (let i = 0; i < 4; i += 1) {
    assert.equal((await operation.submit(BODY)).kind, "failed");
  }

  assert.equal((await operation.submit(BODY)).kind, "rejected");
  assert.equal(storage.names().length, 0);
  assert.equal(operation.view.locked, false);

  const [first] = backend.posts();

  assert.equal((await backend.replay(first)).status, 503);
  assert.equal(backend.rows.length, 0);

  assert.equal((await operation.submit(OTHER)).kind, "succeeded");
  assert.equal(backend.keys().length, 2);
});

test("clave ya usada con otro contenido (422): nada se guarda, la operacion se conserva y no nace otra clave", async () => {
  const { backend, storage, tab } = world();

  backend.postFaults.push(json({ detail: { code: "IDEMPOTENCY_KEY_REUSED", message: "reusada" } }, 422));

  const { operation } = tab();

  assert.deepEqual(await operation.submit(BODY), { kind: "mismatch" });
  assert.equal(storage.entries()[0].state, "unresolved");
  assert.equal(operation.view.locked, false);
  assert.deepEqual(await operation.submit(BODY), { kind: "pending", reason: "unverified" });
  assert.equal(backend.posts().length, 1);
  assert.equal(backend.keys().length, 1);
});

test("rechazo definitivo en el primer envio: la clave se conserva, el contenido corregido viaja con ella y queda un solo registro", async () => {
  for (const status of [400, 401, 403, 404, 409, 422, 429]) {
    const { backend, storage, tab } = world();

    backend.postFaults.push(json({ detail: "Campo obligatorio vacio: NOMBRE" }, status));

    const { operation } = tab();

    assert.deepEqual(await operation.submit(BODY), { kind: "rejected", message: "Campo obligatorio vacio: NOMBRE" }, String(status));
    assert.equal(storage.entries()[0].state, "rejected");
    assert.equal(operation.view.locked, false);
    assert.equal(backend.statuses().length, 0);
    // Reabrir no consulta ni muestra avisos.
    assert.deepEqual(await tab().operation.recover(), { kind: "idle" });

    assert.equal((await tab().operation.submit(OTHER)).kind, "succeeded", String(status));
    assert.equal(backend.keys().length, 1);

    // Una copia del envio rechazado que llegue despues no agrega otro registro.
    await backend.replay(backend.posts()[0]);
    assert.equal(backend.rows.length, 1);
  }
});

test("rechazo definitivo y copia que SI escribio: la correccion no duplica; se reconoce lo guardado", async () => {
  const { backend, tab } = world();

  backend.postFaults.push(json({ detail: "demasiadas solicitudes" }, 429));

  const { operation } = tab();

  await operation.submit(BODY);
  await backend.replay(backend.posts()[0]);

  assert.deepEqual(await operation.submit(OTHER), { kind: "succeeded", registroId: "reg-1", recovered: true });
  assert.equal(backend.rows.length, 1);
});

test("el mismo rechazo despues de un envio sin confirmar NO libera la clave", async () => {
  const { backend, storage, tab } = world();

  backend.postFaults.push("never-arrives", json({ detail: "Campo obligatorio vacio: NOMBRE" }, 400));

  const { operation } = tab();

  await operation.submit(BODY);

  const [{ key }] = storage.entries();

  assert.deepEqual(await operation.submit(BODY), { kind: "pending", reason: "not_found" });
  assert.equal(storage.entries()[0].key, key);
});

test("5xx y 408 sin codigo son ambiguos: se consulta y se conserva la clave", async () => {
  for (const status of [408, 500, 502, 503, 504]) {
    const { backend, storage, tab } = world();

    backend.postFaults.push(new Response("<html>Bad Gateway</html>", { status }));
    assert.deepEqual(await tab().operation.submit(BODY), { kind: "pending", reason: "not_found" }, String(status));
    assert.equal(storage.entries()[0].state, "unresolved");
  }
});

test("backend apagado despues de un envio sin confirmar: no se reenvia (la cabecera ya no protegeria)", async () => {
  const { backend, tab } = world();

  backend.postFaults.push("lose-response");
  backend.statusFaults.push(...Array(POLL_DELAYS_MS.length).fill("offline"));

  const { operation } = tab();

  await operation.submit(BODY);
  backend.enabled = false;

  assert.deepEqual(await operation.submit(BODY), { kind: "pending", reason: "unavailable" });
  assert.deepEqual(await tab().operation.recover(), { kind: "pending", reason: "unavailable" });
  assert.equal(backend.posts().length, 1);
  assert.equal(backend.rows.length, 1);
});

// --- cancelar la espera ----------------------------------------------------------------------------------------------------------------

test("dejar de esperar entre consultas: se detienen y la operacion se conserva", async () => {
  const { backend, storage, tab } = world();

  backend.outcomes.push("running");

  const waiting = tab({ onSleep: () => waiting.operation.stop() });
  const outcome = await waiting.operation.submit(BODY);

  assert.deepEqual(outcome, { kind: "pending", reason: "stopped" });
  assert.equal(backend.statuses().length, 0);
  assert.equal(storage.entries().length, 1);
  assert.deepEqual(waiting.operation.view.outcome, { kind: "pending", reason: "stopped" });
  assert.equal(waiting.operation.view.activity, null);

  // Cancelar la espera no cancelo la escritura.
  backend.finish(backend.keys()[0]);
  assert.equal((await waiting.operation.submit(BODY)).kind, "succeeded");
  assert.equal(backend.rows.length, 1);
});

test("dejar de esperar con el envio en vuelo: se aborta la espera, no se consulta mas y el reintento no duplica", async () => {
  const { backend, tab } = world();
  let signal;
  const flying = tab({
    fetch: async (url, init) => {
      await backend.fetch(url, init);
      signal = init.signal;

      return new Promise((_resolve, reject) => init.signal.addEventListener("abort", () => reject(new DOMException("abort", "AbortError"))));
    },
  });
  const pending = flying.operation.submit(BODY);

  while (!signal) {
    await new Promise((resolve) => setImmediate(resolve));
  }

  flying.operation.stop();

  assert.deepEqual(await pending, { kind: "pending", reason: "stopped" });
  assert.equal(signal.aborted, true);
  assert.equal(backend.statuses().length, 0);
  assert.equal((await tab().operation.submit(BODY)).kind, "succeeded");
  assert.equal(backend.rows.length, 1);
});

test("dejar de esperar antes de que salga el envio: no se envia nada", async () => {
  const { backend, tab } = world();
  const { operation } = tab();
  const pending = operation.submit(BODY);

  operation.stop();

  assert.deepEqual(await pending, { kind: "pending", reason: "stopped" });
  assert.equal(backend.posts().length, 0);
});

// --- entre pestanas y almacenamiento ---------------------------------------------------------------------------------------------------

test("eventos de otra pestana: el exito se conserva aunque despues se borre; un contenido bloqueado no sale con otra clave", async () => {
  const { backend, storage, tab } = world();
  const name = storageKey(SCOPE);
  const watcher = tab();

  backend.postFaults.push("never-arrives");
  await watcher.operation.submit(BODY);
  assert.equal(watcher.operation.view.locked, true);

  // Otra pestana descarta el envio.
  storage.removeItem(name);
  watcher.operation.onStorage(name, null);

  assert.deepEqual(watcher.operation.view.outcome, { kind: "review", reason: "elsewhere" });
  assert.deepEqual(await watcher.operation.submit(BODY), { kind: "review", reason: "elsewhere" });
  // Comprobar no quita la proteccion; solo la declaracion explicita de otro registro.
  await watcher.operation.recover();
  assert.deepEqual(await watcher.operation.submit(BODY), { kind: "review", reason: "elsewhere" });
  assert.equal(backend.posts().length, 1);

  const idle = tab();
  const entry = { v: 1, key: backend.keys()[0], fingerprint: "a".repeat(64), createdAt: Date.UTC(2026, 10, 30, 12), state: "succeeded", sends: 1, posts: 1, registroId: "reg-9" };

  idle.operation.onStorage(name, JSON.stringify(entry));
  idle.operation.onStorage(name, null);
  assert.deepEqual(idle.operation.view.outcome, { kind: "succeeded", registroId: "reg-9", recovered: true });

  idle.operation.onStorage("otra-clave", null);
  assert.equal(idle.operation.view.outcome.kind, "succeeded");
});

test("sin poder guardar la operacion no se envia nada", async () => {
  const fail = () => {
    throw new Error("QuotaExceededError");
  };
  const storages = [null, { getItem: () => null, setItem: fail, removeItem: () => {} }, { getItem: fail, setItem: fail, removeItem: fail }];

  for (const storage of storages) {
    const { backend, tab } = world();
    const { operation } = tab({ storage });

    assert.deepEqual(await operation.submit(BODY), { kind: "rejected", message: MSG_NO_STORAGE });
    assert.equal(backend.posts().length, 0);
    assert.equal(operationNotice(operation.view), null);
  }
});

test("no existe forma de descartar una operacion sin exito", async () => {
  const states = [["never-arrives"], [json({ detail: { code: "IDEMPOTENCY_KEY_REUSED" } }, 422)], [json({ detail: "x" }, 400)]];

  for (const faults of states) {
    const { backend, storage, tab } = world();

    backend.postFaults.push(...faults);

    const { operation } = tab();

    await operation.submit(BODY);

    const before = storage.dump();

    assert.equal(operation.discard, undefined);
    operation.complete();
    operation.stop();
    assert.equal(storage.dump(), before);
  }
});

// Secuencias aleatorias REPRODUCIBLES: varias pestanas y recargas, fallas, contenidos distintos y copias demoradas o repetidas de envios anteriores.
test("propiedad: nunca nace una clave mientras otra pueda escribir, ni hay mas de un registro sin que la persona lo haya visto", async () => {
  let rotations = 0;
  let closedKeys = 0;

  for (let seed = 1; seed <= 400; seed += 1) {
    let state = seed;
    const random = (limit) => {
      state = (state * 48271) % 2147483647;

      return state % limit;
    };
    const pick = (items) => items[random(items.length)];
    const { backend, tab, clock } = world();
    let acknowledged = 0;
    let current = tab();
    const known = new Set();
    const send = backend.fetch;
    const canStillWrite = (key) => {
      const job = backend.jobs.get(key);

      return !job || !(job.state === "succeeded" || job.sealed === true || (job.state === "failed" && job.attempts >= 5));
    };

    backend.fetch = (url, init) => {
      const key = init.headers?.["Idempotency-Key"];

      if (key && !known.has(key)) {
        for (const previous of known) {
          assert.equal(canStillWrite(previous), false, `semilla ${seed}: clave nueva mientras ${previous} podia escribir`);
          rotations += 1;
        }

        known.add(key);
      }

      return send(url, init);
    };
    current = tab();

    for (let step = 0; step < 40; step += 1) {
      if (random(6) === 0) {
        clock.now += pick([30000, 119000, 121000, 600000]);
      }

      if (random(25) === 0) {
        backend.draining = !backend.draining;
      }

      if (random(10) === 0) {
        backend.closeFaults.push(pick(["offline", "lose-response", json({ detail: { code: "IDEMPOTENCY_STATE_UNKNOWN" } }, 503)]));
      }

      switch (random(11)) {
        case 9:
        case 10:
          if (current.armed().length > 0) {
            await current.fire();
          }
          break;
        case 0:
        case 1:
          backend.outcomes.push(pick(["ok", "ok", "fail", "fail", "running", "stopped"]));

          if (random(2) === 0) {
            backend.postFaults.push(pick(["lose-response", "never-arrives", new Response("x", { status: 502 }), json({ detail: "rechazo" }, 400), json({ detail: "limite" }, 429)]));
          }

          if (random(4) === 0) {
            backend.statusFaults.push(pick(["offline", json({ detail: "x" }, 404), json({ detail: "x" }, 500)]));
          }

          await current.operation.submit(pick([BODY, BODY, OTHER]));
          break;
        case 2:
          current = tab();
          await current.operation.recover();
          break;
        case 3: {
          const running = [...backend.jobs].filter(([, job]) => job.state === "running");

          if (running.length > 0) {
            backend.finish(pick(running)[0], pick(["ok", "fail"]));
          }
          break;
        }
        case 4:
          await Promise.all(backend.deliverLate());
          break;
        case 5: {
          const posts = backend.posts();

          if (posts.length > 0) {
            await backend.replay(pick(posts));
          }
          break;
        }
        case 6:
          // La persona ve el aviso de guardado (o el flujo termina) y sale.
          if (current.operation.view.outcome.kind === "succeeded") {
            current.operation.complete();
            acknowledged += 1;
            current = tab();
          }
          break;
        default:
          backend.outcomes.push(pick(["ok", "fail"]));
          await current.operation.submit(BODY);
      }

      assert.ok(backend.rows.length <= acknowledged + 1, `semilla ${seed}: ${backend.rows.length} registros con ${acknowledged} vistos`);
    }

    backend.draining = false;

    const closedRows = [...backend.jobs].filter(([, job]) => job.sealed).map(([, job]) => job.registroId);

    closedKeys += closedRows.length;
    await Promise.all(backend.deliverLate());

    for (const request of backend.posts()) {
      await backend.replay(request);
    }

    // Una clave cerrada no tiene fila, ni siquiera despues de TODAS las copias demoradas.
    assert.ok(!backend.rows.some((row) => row.registroId !== undefined && closedRows.includes(row.registroId)), `semilla ${seed}: cerrada con fila`);

    assert.ok(backend.rows.length <= known.size, `semilla ${seed}: mas registros que claves`);
    assert.equal(new Set(backend.rows.map((row) => row.registroId)).size, backend.rows.length);
  }

  // La propiedad se ejercito: hubo claves sucesivas legitimas.
  assert.ok(rotations > 20, `solo ${rotations} relevos`);
  assert.ok(closedKeys > 20, `solo ${closedKeys} cierres`);
});

test("una entrada ilegible se ignora", async () => {
  const { storage, tab } = world();

  for (const raw of ["{", "null", JSON.stringify({ v: 1, key: "mala" })]) {
    storage.setItem(storageKey(SCOPE), raw);
    assert.deepEqual(await tab().operation.recover(), { kind: "idle" });
  }
});

test("abrir sin nada pendiente no ocupa el turno: un Guardar inmediato se envia", async () => {
  const { backend, tab } = world();
  const { operation } = tab();
  const opening = operation.recover();

  assert.equal((await operation.submit(BODY)).kind, "succeeded");
  assert.deepEqual(await opening, { kind: "idle" });
  assert.equal(backend.posts().length, 1);
});

// --- cierre automatico ------------------------------------------------------------------------------------------------------------------

async function unconfirmed(options = {}) {
  const context = world();

  context.backend.postFaults.push("never-arrives");

  const first = context.tab(options);

  await first.operation.submit(BODY);

  const [{ key }] = context.storage.entries();

  return { ...context, first, key };
}

test("antes de 120 s no se pide el cierre; el temporizador cuenta desde el ultimo envio y, al vencer, solo `closed` libera la clave", async () => {
  const { backend, storage, first, key, clock } = await unconfirmed();

  assert.equal(AUTO_CLOSE_AFTER_MS, 120000);
  assert.equal(backend.closes().length, 0);
  assert.equal(first.armed().length, 1);
  assert.equal(first.armed()[0].ms, storage.entries()[0].lastSentAt + AUTO_CLOSE_AFTER_MS - clock.now);

  await first.fire();

  assert.equal(backend.closes().length, 1);
  assert.deepEqual(first.operation.view.outcome, { kind: "closed" });
  assert.equal(first.operation.view.locked, false);
  assert.equal(storage.names().length, 0);
  assert.equal(first.armed().length, 0);

  // El original demorado ya no puede escribir; la persona decide enviar de nuevo y SOLO entonces nace otra clave.
  assert.equal((await backend.deliverLate()[0]).status, 422);
  assert.equal(backend.posts().length, 1);
  assert.equal((await first.operation.submit(BODY)).kind, "succeeded");
  assert.notEqual(backend.keys()[1], key);
  assert.equal(backend.rows.length, 1);
});

test("a los 119 s Guardar con contenido sin comprobar no cierra; a los 120 s si, sin reenviar", async () => {
  const { backend, clock, tab, key, storage } = await unconfirmed();

  clock.now += 119000;
  assert.deepEqual(await tab().operation.submit(BODY), { kind: "pending", reason: "unverified" });
  assert.equal(backend.closes().length, 0);

  clock.now += 1000;
  assert.deepEqual(await tab().operation.submit(OTHER), { kind: "closed" });
  assert.deepEqual(backend.closes().map((request) => request.key), [key]);
  assert.equal(backend.posts().length, 1);
  assert.equal(storage.names().length, 0);
});

test("al abrir tras recargar y pasado el minimo, se consulta y se cierra solo", async () => {
  const { backend, clock, tab } = await unconfirmed();
  const early = tab();

  assert.deepEqual(await early.operation.recover(), { kind: "pending", reason: "not_found" });
  assert.equal(backend.closes().length, 0);
  assert.equal(early.armed().length, 1);

  clock.now += AUTO_CLOSE_AFTER_MS;
  assert.deepEqual(await tab().operation.recover(), { kind: "closed" });
});

test("el minimo se cuenta desde el ULTIMO envio guardado: un temporizador antiguo no cierra", async () => {
  const { backend, storage, first, clock } = await unconfirmed();
  const name = storageKey(SCOPE);
  const [timer] = first.armed();

  clock.now += timer.ms;
  storage.setItem(name, JSON.stringify({ ...JSON.parse(storage.getItem(name)), lastSentAt: clock.now }));
  timer.fired = true;
  timer.task();

  assert.equal(backend.closes().length, 0);
  assert.equal(first.armed().length, 1);
  assert.equal(first.armed()[0].ms, AUTO_CLOSE_AFTER_MS);
});

test("un envio en curso no se cierra ni se salta; los intentos automaticos tienen limite", async () => {
  const { backend, tab } = world();

  backend.outcomes.push("running");

  const view = tab();

  assert.deepEqual(await view.operation.submit(BODY), { kind: "pending", reason: "in_progress" });

  for (let i = 0; i < MAX_AUTO_ATTEMPTS; i += 1) {
    await view.fire();
  }

  assert.equal(view.armed().length, 0);
  assert.equal(backend.closes().length, 0);
  assert.equal(backend.keys().length, 1);
});

test("cierre sin respuesta clara: la clave se conserva; al repetirlo se resuelve", async () => {
  for (const fault of ["offline", json({ detail: { code: "IDEMPOTENCY_STATE_UNKNOWN" } }, 503), json({ detail: "x" }, 502), json({ detail: "x" }, 403), json({ detail: "x" }, 429)]) {
    const { backend, storage, first, key } = await unconfirmed();

    backend.closeFaults.push(fault);
    await first.fire();

    assert.equal(first.operation.view.outcome.kind, "pending");
    assert.equal(storage.entries()[0].key, key);
    await first.fire();
    assert.deepEqual(first.operation.view.outcome, { kind: "closed" });
  }
});

test("el servidor cerro pero la respuesta se perdio: la consulta siguiente lo confirma y libera", async () => {
  const { backend, storage, first, tab } = await unconfirmed();

  backend.closeFaults.push("lose-response");
  await first.fire();
  assert.equal(storage.entries().length, 1);

  assert.deepEqual(await tab().operation.recover(), { kind: "closed" });
});

test("carrera en el cierre: si el envio llega antes que el sello, se reconoce guardado y no nace otra clave", async () => {
  const { backend, first, storage } = await unconfirmed();
  const send = backend.fetch;

  backend.fetch = async (url, init) => {
    if (url.endsWith("/close") && backend.rows.length === 0) {
      await backend.deliverLate()[0];
    }

    return send(url, init);
  };

  const watcher = createRecordOperation({ scope: SCOPE, apiUrl: "https://api.invalid", fetch: backend.fetch, storage, now: () => Date.UTC(2026, 10, 30, 12) + AUTO_CLOSE_AFTER_MS, sleep: async () => {}, schedule: () => () => {} });

  first.operation.stop();

  const outcome = await watcher.recover();

  assert.equal(outcome.kind, "succeeded");
  assert.equal(outcome.recovered, true);
  assert.equal(backend.rows.length, 1);
  assert.equal(storage.entries()[0].state, "succeeded");
});

test("fallo confirmado y job cancelado: pasados 120 s se cierran y se puede corregir con otra clave", async () => {
  for (const outcome of ["fail", "stopped"]) {
    const { backend, tab } = world();

    backend.outcomes.push(outcome);

    const view = tab();

    await view.operation.submit(BODY);
    await view.fire();

    assert.deepEqual(view.operation.view.outcome, { kind: "closed" }, outcome);
    assert.equal((await view.operation.submit(OTHER)).kind, "succeeded");
    assert.equal(backend.keys().length, 2);
    assert.equal(backend.rows.length, 1);
  }
});

test("limite de reintentos: el cierre automatico saca la operacion del bloqueo", async () => {
  const { backend, tab } = world();

  backend.postFaults.push(...Array(MAX_SENDS).fill("never-arrives"));

  const view = tab();

  for (let i = 0; i < MAX_SENDS; i += 1) {
    await view.operation.submit(BODY);
  }

  assert.deepEqual(view.operation.view.outcome, { kind: "review", reason: "limit" });
  await view.fire();
  assert.deepEqual(view.operation.view.outcome, { kind: "closed" });
});

test("dejar la pagina cancela el cierre programado", async () => {
  const { first, backend } = await unconfirmed();

  first.operation.stop();

  assert.equal(first.armed().length, 0);
  assert.equal(backend.closes().length, 0);
});

// --- vigencia, reloj y horizonte ------------------------------------------------------------------------------------------------------

test("clave vencida o reloj desfasado: no nace otra hasta que el servidor la cierra; despues se usa su hora", async () => {
  for (const offset of [2 * KEY_TTL_MS, -60 * 60 * 1000]) {
    const { backend, server, storage, tab, clock } = world();

    server.offset = offset;

    const view = tab();

    assert.deepEqual(await view.operation.submit(BODY), { kind: "pending", reason: "expired" });

    const [{ key }] = storage.entries();

    assert.deepEqual(await view.operation.submit(OTHER), { kind: "mismatch" });
    assert.equal(backend.keys().length, 1);

    await view.fire();
    assert.deepEqual(view.operation.view.outcome, { kind: "closed" });
    assert.equal(storage.names().length, 0);

    assert.equal((await view.operation.submit(BODY)).kind, "succeeded");
    assert.notEqual(backend.keys()[1], key);
    assert.equal(Number(backend.keys()[1].split(".")[0]), clock.now + server.offset);
    assert.equal(backend.rows.length, 1);
  }
});

test("a las 25 horas ya no se reenvia, pero se recupera: consulta y cierre", async () => {
  const { backend, clock, tab } = await unconfirmed();

  clock.now += KEY_TTL_MS + 3600000;
  assert.deepEqual(await tab().operation.submit(BODY), { kind: "closed" });
  assert.equal(backend.posts().length, 1);
});

test("mas de 150 dias: queda bloqueada sin red, sin cierre y sin otra clave", async () => {
  const { backend, storage, clock, tab, key } = await unconfirmed();

  clock.now += KEY_HORIZON_MS + 1000;

  const requests = backend.requests.length;
  const later = tab();

  assert.deepEqual(await later.operation.recover(), { kind: "review", reason: "unverifiable" });
  assert.deepEqual(await later.operation.submit(OTHER), { kind: "review", reason: "unverifiable" });
  later.operation.complete();

  assert.equal(backend.requests.length, requests);
  assert.equal(later.armed().length, 0);
  assert.equal(storage.entries()[0].key, key);
});

test("clave cerrada informada por el envio (422): se libera y no se reenvia sola", async () => {
  const { backend, storage, tab } = world();

  backend.postFaults.push(json({ detail: { code: "IDEMPOTENCY_KEY_CLOSED" } }, 422));

  assert.deepEqual(await tab().operation.submit(BODY), { kind: "closed" });
  assert.equal(storage.names().length, 0);
  assert.equal(backend.posts().length, 1);
});

// --- auditoria de exitos recuperados -----------------------------------------------------------------------------------------------------

test("un exito conocido por consulta se confirma con la mutacion explicita; un POST con exito no la necesita", async () => {
  const direct = world();

  await direct.tab().operation.submit(BODY);
  assert.equal(direct.backend.closes().length, 0);

  const recovered = world();

  recovered.backend.postFaults.push("lose-response");

  const outcome = await recovered.tab().operation.submit(BODY);

  assert.equal(outcome.kind, "succeeded");
  assert.equal(recovered.backend.closes().length, 1);
  assert.equal(recovered.storage.entries()[0].audited, true);
  assert.equal(recovered.backend.audits.size, 1);
});

test("si la confirmacion no llega, queda pendiente y se reintenta al volver a abrir", async () => {
  const { backend, storage, tab } = world();

  backend.postFaults.push("lose-response");
  backend.closeFaults.push("offline", "offline");

  assert.equal((await tab().operation.submit(BODY)).kind, "succeeded");
  assert.equal(storage.entries()[0].audited, false);

  const reloaded = tab();

  assert.equal((await reloaded.operation.recover()).recovered, true);
  assert.equal(storage.entries()[0].audited, true);
  assert.equal(backend.closes().length, 3);
});

// --- sin alta idempotente anunciada (drain / off) ----------------------------------------------------------------------------------

test("sin funcion anunciada y sin pendientes: ni red ni almacenamiento; el alta de siempre queda libre", async () => {
  const { backend, storage, tab } = world();
  const legacy = tab({ admitsNew: false });

  assert.deepEqual(await legacy.operation.recover(), { kind: "idle" });
  assert.deepEqual(await legacy.operation.submit(BODY), { kind: "idle" });
  assert.equal(backend.requests.length, 0);
  assert.equal(storage.names().length, 0);
});

test("sin funcion anunciada, un pendiente no se elude: nunca se envia la clave; se resuelve antes de permitir el alta de siempre", async () => {
  const { backend, clock, tab } = await unconfirmed();
  const legacy = tab({ admitsNew: false });

  backend.draining = true;
  assert.equal((await legacy.operation.submit(OTHER)).kind, "pending");
  assert.equal(backend.posts().length, 1);

  clock.now += AUTO_CLOSE_AFTER_MS;
  assert.deepEqual(await legacy.operation.submit(OTHER), { kind: "closed" });
  assert.deepEqual(await legacy.operation.submit(OTHER), { kind: "idle" });
  assert.equal(backend.posts().length, 1);
});

test("sin funcion anunciada tambien se cierra una clave conservada tras un rechazo", async () => {
  const { backend, clock, tab } = world();

  backend.postFaults.push(json({ detail: "x" }, 400));
  await tab().operation.submit(BODY);
  clock.now += AUTO_CLOSE_AFTER_MS;

  assert.deepEqual(await tab({ admitsNew: false }).operation.submit(BODY), { kind: "closed" });
});

test("funcion apagada con un pendiente: sin rutas de recuperacion el alta sigue bloqueada", async () => {
  const { backend, clock, tab, storage } = await unconfirmed();

  backend.enabled = false;
  clock.now += 10 * AUTO_CLOSE_AFTER_MS;

  assert.deepEqual(await tab({ admitsNew: false }).operation.submit(BODY), { kind: "pending", reason: "unavailable" });
  assert.equal(storage.entries().length, 1);
  assert.equal(backend.rows.length, 0);
});

test("drain responde al envio con un rechazo y la operacion queda para cerrarse", async () => {
  const { backend, storage, tab } = world();

  backend.draining = true;

  const view = tab();

  assert.deepEqual(await view.operation.submit(BODY), { kind: "pending", reason: "draining" });
  assert.equal(storage.entries().length, 1);
  await view.fire();
  assert.deepEqual(view.operation.view.outcome, { kind: "closed" });
});

// --- E2-7: avisos que solo prometen lo que puede ocurrir -----------------------------------------------------------------------------

const { MSG_AUTO_CHECK, MSG_AUTO_UNLOCK, MSG_AUTO_NEXT, MSG_NO_AUTO_CHECK } = lib;
const noticeText = (tab) => operationNotice(tab.operation.view).text;

test("con un cierre posible el aviso lo anuncia; sin consulta o sin permiso no promete nada", async () => {
  const open = await unconfirmed();

  assert.equal(open.first.operation.view.autoCheck, true);
  assert.ok(noticeText(open.first).includes(MSG_AUTO_CHECK));
  assert.ok(!noticeText(open.first).includes(MSG_NO_AUTO_CHECK));

  for (const status of [404, 401, 403]) {
    const { backend, tab } = world();

    backend.postFaults.push("lose-response");
    backend.statusFaults.push(json({ detail: "x" }, status));

    const view = tab();

    await view.operation.submit(BODY);
    assert.equal(view.operation.view.autoCheck, false, String(status));
    assert.ok(!noticeText(view).includes(MSG_AUTO_CHECK), String(status));
    assert.ok(noticeText(view).includes(MSG_NO_AUTO_CHECK), String(status));
  }
});

test("agotados los cierres automaticos el aviso deja de prometerlos", async () => {
  const { backend, first } = await unconfirmed();

  backend.statusFaults.push(...Array(50).fill("offline"));
  backend.closeFaults.push(...Array(50).fill("offline"));

  for (let attempt = 0; attempt < MAX_AUTO_ATTEMPTS; attempt += 1) {
    await first.fire();
  }

  assert.equal(first.armed().length, 0);
  assert.equal(first.operation.view.autoCheck, false);
  assert.ok(noticeText(first).includes(MSG_NO_AUTO_CHECK));
  assert.ok(!noticeText(first).includes(MSG_AUTO_CHECK));
});

test("un fallo confirmado anuncia el desbloqueo, y al vencer se desbloquea de verdad", async () => {
  const { backend, tab } = world();

  backend.outcomes.push("fail");

  const view = tab();

  await view.operation.submit(BODY);
  assert.equal(view.operation.view.locked, true);
  assert.ok(noticeText(view).includes(MSG_AUTO_UNLOCK));

  const other = tab();

  other.operation.onStorage(storageKey(SCOPE), JSON.stringify({ v: 1, key: backend.keys()[0], createdAt: 1, lastSentAt: 1, state: "failed", sends: 0 }));
  assert.equal(other.operation.view.locked, false);
  assert.ok(noticeText(other).includes(MSG_AUTO_NEXT));

  await view.fire();
  assert.deepEqual(view.operation.view.outcome, { kind: "closed" });
  assert.equal(view.operation.view.locked, false);
  assert.equal(view.operation.view.autoCheck, false);
  assert.match(noticeText(view), /si está vacío, captúralos de nuevo/);
});

test("el controlador declara con que capacidad se creo", () => {
  const { tab } = world();

  assert.equal(tab().operation.admitsNew, true);
  assert.equal(tab({ admitsNew: false }).operation.admitsNew, false);
});
