// Casos V2 del plan de validacion (docs/prototipos/cat-objetivos-plan-validacion.md). Cada uno: [caso, titulo, consulta, guion que corre en la pagina].
const GRID = 'await until(() => text().includes("Antes de publicar"), "la cuadricula");';
const MISSING = "Norte demo · Modelo B";
const FIRST = "Centro demo · Modelo A";
// «Aprobar» del bloque (LoadingButton repite su texto); no los de anulacion ni reapertura.
const APPROVE = 'all("button").find((node) => label(node).startsWith("Aprobar") && !/anulación|reapertura/.test(label(node)))';

// Cambiar la vista del plan (control segmentado Captura / Configuración).
const TO = (view) => `await click(all('[role="radio"]').find((node) => label(node) === "${view}"));`;

export const CASES = [
  ["V2.1", "alta vacia da la lista de problemas; completa envia la configuracion esperada", "vista=nuevo&sesion=beto", `
    await until(() => field("plan-name") && field("plan-dataset").options.length > 1, "el formulario");
    check(checkbox("Indicador 1") && !text().includes("ind1"), "muestra la clave interna del indicador");
    await press("Crear plan");
    check(text().includes("Revisa la configuración") && text().includes("Indica el nombre del plan.") && calls("create").length === 0, "el alta vacia no se detuvo");

    await type(field("plan-name"), "Plan nuevo");
    await type(field("plan-dataset"), "int_objetivos");
    await press("Añadir dimensión");
    for (const [at, name, catalog] of [[0, "Sucursal", "cat-sucursales"], [1, "Modelo", "cat-modelos"]]) {
      await type(field("dim-label-" + at), name);
      await type(field("dim-catalog-" + at), catalog);
      await until(() => field("dim-field-" + at).options.length > 1, "los campos del catalogo");
      await type(field("dim-field-" + at), "nombre");
    }
    check(!button("Añadir dimensión"), "se ofrece una tercera dimension");
    await type(field("ind-label-0"), "Unidades");
    await type(field("block-label-0"), "Por sucursal");
    await press("Añadir bloque");
    await type(field("block-label-1"), "Por canal");
    await click(all("fieldset")[1].querySelector("input"));
    await type(field("plan-from"), "2030-01");
    await type(field("plan-count"), "3");
    await press("Generar periodos");
    await press("Añadir cuadre");
    await type(field("rule-block-0"), "bloque1");
    const second = field("rule-block-0").options[2].value;
    await type(field("rule-against_block-0"), second);
    await type(field("rule-indicator-0"), "ind1");
    await press("Crear plan");
    await until(() => calls("create").length === 1, "la peticion de alta: " + text().slice(-300));

    const [org, name, dataset, config] = calls("create")[0].args;
    check(org === "org-demo" && name === "Plan nuevo" && dataset === "int_objetivos" && config.version === 1, "cabecera distinta");
    check(config.dimensions.length === 2 && config.dimensions.every((item) => item.label_field_id === "nombre"), "dimensiones distintas");
    check(config.blocks.length === 2 && config.blocks.every((item) => item.indicators.includes("ind1")), "bloques distintos");
    check(config.periods.map((item) => item.start + "/" + item.end).join() === "2030-01-01/2030-01-31,2030-02-01/2030-02-28,2030-03-01/2030-03-31", "periodos distintos");
    check(config.reconciliations.length === 1 && config.reconciliations[0].block === "bloque1", "cuadre distinto");
    check((window.__pushed ?? []).join() === "/organizations/org-demo/objective-plans/plan-demo", "no abre el plan creado");
  `],

  ["V2.2", "guardar crea la version siguiente; una version vieja no sobrescribe", "vista=plan&sesion=beto", `
    ${GRID}
    await click(all('[role="radio"]').find((node) => label(node) === "Configuración"));
    await until(() => field("ind-label-0") && field("dim-field-0").options.length > 1, "la configuracion");
    await type(field("ind-label-0"), "Unidades nuevas");
    window.__fail.reconfigure = ["PLAN_CONFIGURATION_CONFLICT", "Otra sesión guardó una versión más reciente.", 409];
    await press("Guardar versión");
    await until(() => text().includes("Otra sesión guardó una versión más reciente."), "el aviso de version vieja");
    check(field("ind-label-0").value === "Unidades nuevas" && calls("reconfigure").length === 1, "perdio lo escrito o reintento solo");
    await press("Guardar versión");
    await until(() => calls("reconfigure").length === 2 && text().includes("Antes de publicar"), "el guardado");
    const sent = calls("reconfigure")[1].args[1];
    check(sent.version === 2, "version enviada " + sent.version);
    check(sent.periods.every((item) => !("closed" in item)), "envia el campo closed");
  `],

  ["V2.3", "nadie se anade como aprobador ni se concede permisos", "vista=plan&sesion=beto", `
    ${GRID}
    await click(all('[role="radio"]').find((node) => label(node) === "Configuración"));
    await until(() => field("grant-member")?.options.length > 1, "las personas");
    const options = [...field("grant-member").options].map((item) => item.value);
    check(!options.includes("beto"), "se ofrece a si mismo en permisos");
    await type(field("grant-member"), "ana");
    await click(checkbox("Capturar"));
    await press("Guardar permisos");
    await until(() => calls("setPermissions").length === 1, "la concesion");
    check(JSON.stringify(calls("setPermissions")[0].args) === JSON.stringify(["org-demo", "ana", "plan-demo", ["capturar"]]), "concesion distinta");
    // beto ya figura como aprobador del doble: solo por eso aparece, para poder quitarse.
    check(Boolean(checkbox("Beto Demo")?.checked), "no puede quitarse");
  `],
  ["V2.3b", "quien no es aprobador no se ve en la lista de aprobadores", "vista=nuevo&sesion=mix", `
    await until(() => checkbox("Ana Demo"), "las personas");
    check(!all("fieldset label").some((node) => norm(node.textContent) === "mix"), "se ofrece a si mismo");
  `],
  ["V2.3c", "quien configura y no aprueba todavia no puede elegirse", "vista=nuevo&sesion=pau", `
    await until(() => checkbox("Ana Demo"), "las personas");
    check(!checkbox("Pau Demo"), "se ofrece a si mismo como aprobador");
  `],

  ["V2.4", "quien captura: guarda, no aprueba ni publica", "sesion=ana&escenario=revision", `
    ${GRID}
    check(button("Guardar borrador") && !button("Aprobar") && !button("Publicar bloque"), "acciones de captura");
  `],
  ["V2.4b", "aprobador: aprueba lo de otra persona, sin capturar", "sesion=beto&escenario=completo", `
    ${GRID}
    check(!button("Guardar borrador") && cells().length === 0, "el aprobador puede capturar");
    const approve = ${APPROVE};
    check(approve && !approve.disabled, "no puede aprobar");
    await click(approve);
    await until(() => text().includes("Aprobada la versión 1."), "la aprobacion");
    check(${APPROVE}.disabled && text().includes("Esta versión ya está aprobada."), "se puede aprobar dos veces");
  `],
  ["V2.4f", "con llaves faltantes no se puede aprobar", "sesion=beto&escenario=revision", `
    ${GRID}
    check(${APPROVE}.disabled && text().includes("Hay puntos pendientes."), "aprueba con pendientes");
  `],
  ["V2.4c", "quien capturo no aprueba su propio lote", "sesion=mix", `
    ${GRID}
    await type(cell("${FIRST}"), "45");
    await press("Guardar borrador");
    await until(() => text().includes("Borrador guardado"), "el guardado");
    check(${APPROVE}.disabled && text().includes("Quien captura no puede aprobar el mismo lote."), "puede aprobar lo suyo");
  `],
  ["V2.4d", "publicador: publicar visible y bloqueado con su motivo", "sesion=pau&escenario=aprobado", `
    ${GRID}
    const publish = button("Publicar bloque");
    check(publish && publish.disabled && !button("Guardar borrador"), "publicacion habilitada o captura ofrecida");
    check(/publicaci[oó]n/i.test(text()), "sin motivo del bloqueo");
  `],
  ["V2.4e", "sin permisos: solo lectura", "sesion=vera&escenario=revision", `
    ${GRID}
    check(cells().length === 0 && !button("Guardar borrador") && !button("Publicar bloque") && !buttons("Aprobar").length && !button("Anular"), "ofrece acciones");
    check(text().includes("Solo lectura"), "no lo dice");
  `],

  ["V2.5", "totales, incompleto, invalido y solo viajan las celdas cambiadas", "sesion=ana", `
    ${GRID}
    const total = () => norm(all("tbody tr").at(-1).textContent);
    check(total().includes("65") && total().includes("Incompleto: falta 1"), "total inicial: " + total());
    await type(cell("${MISSING}"), "5");
    check(total().includes("70") && !total().includes("Incompleto: falta 1Incompleto"), "total con la llave faltante: " + total());
    await type(cell("${FIRST}"), "abc");
    check(cell("${FIRST}").getAttribute("aria-invalid") === "true" && button("Guardar borrador").disabled, "admite un invalido");
    check(!total().includes("110") && total().includes("Incompleto"), "suma el invalido: " + total());
    await type(cell("${FIRST}"), "41");
    await press("Guardar borrador");
    await until(() => calls("saveDraft").length === 1, "el guardado");
    const changes = calls("saveDraft")[0].args[3].changes;
    check(changes.length === 2 && changes.map((item) => item.value).sort().join() === "41,5", "viajan " + JSON.stringify(changes));
  `],
  ["V2.5b", "retirar un valor del borrador envia null", "sesion=ana&escenario=revision", `
    ${GRID}
    check(cell("${FIRST}").value === "70", "sin borrador sembrado");
    await type(cell("${FIRST}"), "");
    await press("Guardar borrador");
    await until(() => calls("saveDraft").length === 1, "el guardado");
    check(calls("saveDraft")[0].args[3].changes.length === 1 && calls("saveDraft")[0].args[3].changes[0].value === null, "no retira");
  `],

  ["V2.6", "409 de dos sesiones: conserva la edicion y marca el conflicto", "sesion=ana&escenario=conflicto", `
    ${GRID}
    await type(cell("${FIRST}"), "45");
    await press("Guardar borrador");
    await until(() => text().includes("Hay una versión más reciente"), "el aviso");
    check(cell("${FIRST}").value === "45", "perdio la edicion");
    await press("Revisar versión actual");
    await until(() => text().includes("también cambiaron en otra sesión"), "la marca");
    check(text().includes("Otra sesión guardó 55") && cell("${FIRST}").value === "45", "no muestra lo ajeno o pierde lo propio");
    await press("Guardar borrador");
    await until(() => calls("saveDraft").length === 2, "el segundo guardado");
    check(calls("saveDraft")[1].args[3].base_version === 1, "base distinta");
  `],

  ["V2.7", "periodo cerrado con permiso: editable y con motivo", "sesion=ana&escenario=cerrado", `
    ${GRID}
    check(cells().length > 0 && text().includes("Periodo cerrado"), "no editable");
    await type(cell("${FIRST}"), "41");
    await type(field("grid-correction"), "Correccion inventada");
    await press("Guardar borrador");
    await until(() => calls("saveDraft").length === 1, "el guardado");
    check(calls("saveDraft")[0].args[3].correction_reason === "Correccion inventada", "sin motivo");
  `],
  ["V2.7b", "periodo cerrado sin permiso: solo lectura", "sesion=carla&escenario=cerrado", `
    ${GRID}
    check(cells().length === 0 && !button("Guardar borrador") && field("grid-correction").disabled, "editable sin permiso");
  `],

  ["V2.8", "salir con cambios al cambiar de periodo o bloque pide confirmacion", "sesion=ana", `
    ${GRID}
    for (const [id, value] of [["grid-period", "2029-12"], ["grid-block", "canal"]]) {
      await type(cell("${FIRST}"), "45");
      const before = field(id).value;
      await type(field(id), value);
      check(dialog() && text().includes("Tienes cambios sin guardar"), "sin confirmacion al cambiar " + id);
      await click([...dialog().querySelectorAll("button")].find((node) => label(node) !== "Salir sin guardar" && node.textContent.trim()));
      check(!dialog() && field(id).value === before && cell("${FIRST}").value === "45", "no se queda con lo escrito en " + id);
      await type(field(id), value);
      await press("Salir sin guardar");
      await until(() => !dialog() && field(id).value === value && cells().length > 0, "no cambia " + id);
    }
  `],
  ["V2.8b", "«Revisar» otro bloque con cambios pide confirmacion", "sesion=mix&escenario=revision", `
    ${GRID}
    await type(field("grid-block"), "canal");
    await until(() => field("grid-block").value === "canal" && cell("${FIRST}"), "el otro bloque");
    await type(cell("${FIRST}"), "45");
    await click(all("li button").find((node) => label(node) === "Revisar"));
    check(dialog(), "sin confirmacion");
  `],
  ["V2.8c", "un enlace con cambios pide confirmacion", "vista=plan&sesion=ana", `
    ${GRID}
    await type(cell("${FIRST}"), "45");
    await click(all("a").find((node) => node.textContent === "Salir de la pantalla"));
    check(dialog() && location.href.includes("index.html"), "salio sin preguntar");
  `],
  ["V2.8d", "pasar a Configuracion con cambios pide confirmacion", "vista=plan&sesion=mix", `
    ${GRID}
    await type(cell("${FIRST}"), "45");
    ${TO("Configuración")}
    check(dialog() && text().includes("Tienes cambios sin guardar"), "cambia de vista sin preguntar");
    await press("Seguir editando");
    check(cell("${FIRST}").value === "45", "no conserva lo escrito");
    ${TO("Configuración")}
    await press("Salir sin guardar");
    await until(() => field("ind-label-0"), "la configuracion");
    check(calls("saveDraft").length === 0, "guardo sin pedirlo");
  `],

  ["V2.8e", "volver a Captura con la configuracion editada pide confirmacion", "vista=plan&sesion=mix", `
    ${GRID}
    ${TO("Configuración")}
    await until(() => field("ind-label-0"), "la configuracion");
    await type(field("ind-label-0"), "Unidades nuevas");
    ${TO("Captura")}
    check(dialog() && text().includes("Tienes cambios sin guardar"), "sin confirmacion");
    await press("Seguir editando");
    check(!dialog() && field("ind-label-0").value === "Unidades nuevas", "no conserva lo escrito");
    ${TO("Captura")}
    await press("Salir sin guardar");
    await until(() => cell("${FIRST}"), "la cuadricula");
    check(calls("reconfigure").length === 0, "guardo sin pedirlo");
  `],
  ["V2.8f", "sin cambios, o ya guardados, se cambia de vista sin preguntar", "vista=plan&sesion=mix", `
    ${GRID}
    ${TO("Configuración")}
    await until(() => field("grant-member")?.options.length > 1, "la configuracion");
    ${TO("Captura")}
    check(!dialog(), "pregunta sin cambios");
    await until(() => cell("${FIRST}"), "la cuadricula");
    ${TO("Configuración")}
    await until(() => field("grant-member")?.options.length > 1, "la configuracion");
    await type(field("grant-member"), "ana");
    await click(checkbox("Capturar"));
    await press("Guardar permisos");
    await until(() => calls("setPermissions").length === 1, "la concesion");
    ${TO("Captura")}
    check(!dialog(), "pregunta tras guardar los permisos");
  `],
  ["V2.8g", "permisos marcados sin guardar tambien piden confirmacion", "vista=plan&sesion=mix", `
    ${GRID}
    ${TO("Configuración")}
    await until(() => field("grant-member")?.options.length > 1, "la configuracion");
    await type(field("grant-member"), "ana");
    await click(checkbox("Capturar"));
    ${TO("Captura")}
    check(dialog(), "sin confirmacion");
  `],

  ["V2.9", "historial solo para quien administra", "vista=plan&sesion=beto", `
    ${GRID}
    await click(buttons("Historial de")[0]);
    await until(() => text().includes("Versión 1 · 40"), "el historial");
  `],
  ["V2.9b", "sin historial para quien no administra", "vista=plan&sesion=ana", `
    ${GRID}
    check(!button("Historial"), "se ofrece el historial");
  `],
  ["V2.9c", "reapertura: aprobar, por quien aprueba, con motivo", "sesion=beto&escenario=cerrado", `
    ${GRID}
    await type(field("grid-period"), "2029-11");
    await until(() => field("grid-reopen"), "la tarjeta de reapertura");
    check(button("Aprobar reapertura").disabled && !button("Reabrir periodo"), "sin motivo o con reabrir");
    await type(field("grid-reopen"), "Calendario ampliado");
    await press("Aprobar reapertura");
    await until(() => calls("approveReopen").length === 1, "la aprobacion");
  `],
  ["V2.9d", "reapertura: reabrir, por quien corrige cerrados", "sesion=ana&escenario=cerrado", `
    ${GRID}
    await type(field("grid-period"), "2029-11");
    await until(() => field("grid-reopen"), "la tarjeta de reapertura");
    check(!button("Aprobar reapertura"), "ofrece aprobar");
    await type(field("grid-reopen"), "Calendario ampliado");
    await press("Reabrir periodo");
    await until(() => calls("reopen").length === 1, "la reapertura");
  `],
];

// V2.10: alta de catalogo. El HTML del formulario con tipo Objetivos se compara entre la base y la copia, y con la bandera encendida.
const OBJECTIVES = `
  await until(() => all('[role="radio"]').some((node) => label(node) === "Objetivos"), "el formulario de alta");
  await click(all('[role="radio"]').find((node) => label(node) === "Objetivos"));
  const form = () => document.querySelector("main").innerHTML;
`;
const remember = (key) => `${OBJECTIVES} check(!text().includes("Plan de objetivos"), "ofrece el plan sin la variable"); window.name = window.name; localStorage.setItem("${key}", form());`;

CASES.push(
  ["V2.10", "formulario de la base", "vista=catalogo&sesion=ana&base=1", remember("v2-base")],
  ["V2.10b", "sin la variable, Objetivos Simple es identico a la base", "vista=catalogo&sesion=ana", `${remember("v2-off")} check(localStorage.getItem("v2-base") === form(), "el HTML difiere de la base");`],
  ["V2.10c", "con la variable aparece el selector y «Plan» abre su pantalla", "vista=catalogo&sesion=ana&bandera=1", `${OBJECTIVES}
    const plan = all('[role="radio"]').find((node) => label(node) === "Plan de objetivos");
    check(plan, "sin selector");
    const copy = document.querySelector("main").cloneNode(true);
    copy.querySelector('[aria-label="Modalidad de objetivos"]').remove();
    check(copy.innerHTML === localStorage.getItem("v2-base"), "cambia algo mas que el selector");
    await click(plan);
    // Elegir el tipo Objetivos ya cuenta como cambio del formulario: primero avisa.
    if (dialog()) await press("Salir sin guardar");
    await until(() => window.__pushed, "la navegacion");
    check((window.__pushed ?? []).join() === "/organizations/org-demo/objective-plans/new", "no abre la pantalla del plan: " + window.__pushed);
  `],
  ["V2.10d", "con datos escritos, pasar a «Plan» pide confirmacion", "vista=catalogo&sesion=ana&bandera=1", `${OBJECTIVES}
    await type(all('input').find((node) => node.type === "text" || !node.getAttribute("type")), "Catalogo demo");
    await click(all('[role="radio"]').find((node) => label(node) === "Plan de objetivos"));
    check(dialog() && !window.__pushed, "salio sin preguntar");
  `],
);
