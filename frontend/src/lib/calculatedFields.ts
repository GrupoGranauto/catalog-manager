// Campos calculados (V1): contrato con el backend y logica de formulario. Modulo puro (sin React) para probarlo con `npm test`.
//
// Espejo del motor del backend (backend/app/services/calculated_fields.py): una prueba compara operaciones, separadores y limites. El BACKEND es la autoridad: aqui solo hay
// validacion de UX (operandos completos, tipos compatibles, divisor distinto de cero) y una inferencia del tipo resultante para MOSTRARLO; al guardar manda la respuesta del
// servidor. Los valores calculados nunca se calculan en el navegador: salen de la vista de BigQuery.
//
// Una formula referencia campos por `campo_id` (no por nombre): por eso un campo calculado se agrega DESPUES de crear los campos normales, desde la pantalla de campos.

// --- contrato -------------------------------------------------------------------------------------------------------

export const CALCULATED_OPERATIONS = ["AGE", "YEARS_MONTHS", "DATE_DIFF", "CONCAT", "ADD", "SUBTRACT", "MULTIPLY", "DIVIDE"] as const;

export type CalculatedOperation = (typeof CALCULATED_OPERATIONS)[number];
export type ArithmeticOperation = "ADD" | "SUBTRACT" | "MULTIPLY" | "DIVIDE";

export const CONCAT_SEPARATORS = [" ", "-", "/", ", ", ""] as const;

export type ConcatSeparator = (typeof CONCAT_SEPARATORS)[number];

export const FORMULA_VERSION = 1;
export const MIN_CONCAT_PARTS = 2;
export const MAX_CONCAT_PARTS = 5;

export interface FieldOperand {
  field: string;
}

export interface SeparatorOperand {
  sep: ConcatSeparator;
}

export interface NumberOperand {
  number: string;
}

export interface AgeFormula {
  v: 1;
  op: "AGE";
  args: FieldOperand[];
  timezone?: string;
}

export interface YearsMonthsFormula {
  v: 1;
  op: "YEARS_MONTHS";
  args: FieldOperand[];
  timezone?: string;
}

export interface DateDiffFormula {
  v: 1;
  op: "DATE_DIFF";
  args: FieldOperand[];
  timezone?: string;
}

export interface ConcatFormula {
  v: 1;
  op: "CONCAT";
  args: (FieldOperand | SeparatorOperand)[];
  null_as_empty?: boolean;
}

export interface ArithmeticFormula {
  v: 1;
  op: ArithmeticOperation;
  args: (FieldOperand | NumberOperand)[];
}

// Cruce con otro catalogo: se define en «Referencia», no en el editor de formulas.
export interface LookupFormula {
  v: 1;
  op: "LOOKUP";
  args: FieldOperand[];
  origen: { catalogo_id: string; llave_id: string; valor_id: string };
  tipo: string;
}

export type CalculatedFormula = AgeFormula | YearsMonthsFormula | DateDiffFormula | ConcatFormula | ArithmeticFormula | LookupFormula;
export type EditableFormula = Exclude<CalculatedFormula, LookupFormula>;

export type CalculatedResultType = "INT64" | "NUMERIC" | "STRING";

// Lo minimo que el modulo necesita de un campo del esquema (CatalogField lo cumple). VIEWER y EDITOR reciben `calculado` pero NO `calculo`.
export interface CalculableField {
  campo_id: string;
  nombre_campo: string;
  etiqueta: string;
  tipo: string;
  activo?: boolean;
  calculado?: boolean;
  calculo?: CalculatedFormula | null;
}

export const OPERATION_LABELS: Record<CalculatedOperation, string> = {
  AGE: "Edad desde fecha",
  YEARS_MONTHS: "Años y meses desde fecha",
  DATE_DIFF: "Días entre fechas",
  CONCAT: "Concatenar texto",
  ADD: "Sumar",
  SUBTRACT: "Restar",
  MULTIPLY: "Multiplicar",
  DIVIDE: "Dividir",
};

export const SEPARATOR_LABELS: Record<ConcatSeparator, string> = {
  " ": "Espacio",
  "-": "Guion (-)",
  "/": "Diagonal (/)",
  ", ": "Coma y espacio (, )",
  "": "Sin separador",
};

export const MSG_CALCULATED_NOT_CAPTURED = "Los campos calculados no se capturan manualmente.";
export const MSG_CALCULATED_ON_SAVE = "Se calcula automáticamente al guardar.";
export const MSG_CALCULATED_CONVERSION = "Un campo no puede convertirse de normal a calculado ni de calculado a normal: crea un campo nuevo.";
export const MSG_IMPORT_CALCULATED_NOTE = "Los campos calculados se generan automáticamente y no deben incluirse en el archivo.";
export const MSG_EXPORT_NOT_IMPORTABLE =
  "Los campos calculados se exportan con su valor final. El archivo exportado es de consulta: para importar datos usa la plantilla de importación.";

// --- bandera de interfaz ------------------------------------------------------------------------------------------

// Solo OCULTA la interfaz para crear campos calculados mientras el backend no los tenga habilitados; la seguridad es del backend (con su bandera apagada responde 409). Apagada por
// defecto. Se escribe con el nombre literal para que Next lo incruste al compilar.
export function calculatedFieldsEnabled(): boolean {
  return process.env.NEXT_PUBLIC_CALCULATED_FIELDS_ENABLED === "true";
}

// --- campos ---------------------------------------------------------------------------------------------------------

export const isCalculatedField = (field: { calculado?: boolean }): boolean => field.calculado === true;

const DATE_TYPES: readonly string[] = ["DATE", "DATETIME", "TIMESTAMP"];
const CONCAT_TYPES: readonly string[] = ["STRING", "INT64", "NUMERIC"];
const NUMBER_TYPES: readonly string[] = ["INT64", "NUMERIC"];

export const isDateOperation = (op: string): op is "AGE" | "YEARS_MONTHS" | "DATE_DIFF" => op === "AGE" || op === "YEARS_MONTHS" || op === "DATE_DIFF";

export function allowedTypesFor(op: CalculatedOperation): readonly string[] {
  if (isDateOperation(op)) {
    return DATE_TYPES;
  }

  return op === "CONCAT" ? CONCAT_TYPES : NUMBER_TYPES;
}

// Campos que una formula puede usar como operando: normales, activos y de un tipo compatible (nunca calculados, IMAGEN ni BOOL).
export function eligibleFields<T extends CalculableField>(op: CalculatedOperation, fields: readonly T[]): T[] {
  const allowed = allowedTypesFor(op);

  return fields.filter((field) => field.activo !== false && !isCalculatedField(field) && allowed.includes(field.tipo.toUpperCase()));
}

// Campos que se capturan a mano (el formulario de registros y la plantilla de importacion).
export function capturableFields<T extends { calculado?: boolean }>(fields: readonly T[]): T[] {
  return fields.filter((field) => !isCalculatedField(field));
}

export function calculatedFieldsOf<T extends { calculado?: boolean }>(fields: readonly T[]): T[] {
  return fields.filter(isCalculatedField);
}

// --- borrador del formulario ----------------------------------------------------------------------------------------

export type OperandDraft = { kind: "field"; campoId: string } | { kind: "number"; text: string };
export type ConcatPartDraft = { kind: "field"; campoId: string } | { kind: "sep"; sep: ConcatSeparator };

export interface FormulaDraft {
  op: CalculatedOperation;
  // AGE: fecha de nacimiento; DATE_DIFF: fecha inicial (campo_id).
  source: string;
  // "" = hoy; si no, el campo_id de la fecha de referencia (AGE) o la fecha final (DATE_DIFF).
  reference: string;
  parts: ConcatPartDraft[];
  nullAsEmpty: boolean;
  left: OperandDraft;
  right: OperandDraft;
  // Zona de una formula existente: se conserva al editar. Una formula nueva no la manda y el backend aplica la suya (no se fija en la interfaz).
  timezone?: string;
}

export function emptyDraft(op: CalculatedOperation = "AGE"): FormulaDraft {
  return {
    op,
    source: "",
    reference: "",
    parts: [
      { kind: "field", campoId: "" },
      { kind: "sep", sep: " " },
      { kind: "field", campoId: "" },
    ],
    nullAsEmpty: false,
    left: { kind: "field", campoId: "" },
    right: { kind: "number", text: "" },
  };
}

export function draftFromFormula(formula: EditableFormula): FormulaDraft {
  const draft = emptyDraft(formula.op);

  switch (formula.op) {
    case "AGE":
    case "YEARS_MONTHS":
    case "DATE_DIFF":
      return {
        ...draft,
        source: formula.args[0]?.field ?? "",
        reference: formula.args[1]?.field ?? "",
        timezone: formula.timezone,
      };

    case "CONCAT":
      return {
        ...draft,
        parts: formula.args.map((arg): ConcatPartDraft => ("field" in arg ? { kind: "field", campoId: arg.field } : { kind: "sep", sep: arg.sep })),
        nullAsEmpty: formula.null_as_empty === true,
      };

    default: {
      const toDraft = (arg: FieldOperand | NumberOperand | undefined): OperandDraft =>
        arg && "number" in arg ? { kind: "number", text: arg.number } : { kind: "field", campoId: arg?.field ?? "" };

      return { ...draft, left: toDraft(formula.args[0]), right: toDraft(formula.args[1]) };
    }
  }
}

// Cambio de operacion en el editor: se conserva TODO lo que sigue siendo valido para la nueva operacion y solo se limpia lo que la nueva operacion vuelve invalido
// (p. ej. PRECIO x CANTIDAD -> SUMAR conserva ambos; EDAD -> MULTIPLICAR pide operandos nuevos). El resto del borrador (lo de otras operaciones) no se toca, asi que volver
// a una operacion anterior recupera lo que se habia elegido. La zona de una formula existente solo se conserva en AGE y DATE_DIFF.
export function transitionDraft(draft: FormulaDraft, op: CalculatedOperation, fields: readonly CalculableField[]): FormulaDraft {
  const allowed = new Set(eligibleFields(op, fields).map((field) => field.campo_id));
  const keep = (campoId: string) => (allowed.has(campoId) ? campoId : "");
  const next: FormulaDraft = { ...draft, op, timezone: isDateOperation(op) ? draft.timezone : undefined };

  if (isDateOperation(op)) {
    return { ...next, source: keep(draft.source), reference: keep(draft.reference) };
  }

  if (op === "CONCAT") {
    return { ...next, parts: draft.parts.map((part): ConcatPartDraft => (part.kind === "field" ? { kind: "field", campoId: keep(part.campoId) } : part)) };
  }

  const operand = (value: OperandDraft): OperandDraft => (value.kind === "field" ? { kind: "field", campoId: keep(value.campoId) } : value);

  return { ...next, left: operand(draft.left), right: operand(draft.right) };
}

// --- validacion de UX -----------------------------------------------------------------------------------------------

const NUMBER_TEXT = /^-?[0-9]{1,29}(\.[0-9]{1,9})?$/;

export const isArithmetic = (op: CalculatedOperation): op is ArithmeticOperation => op === "ADD" || op === "SUBTRACT" || op === "MULTIPLY" || op === "DIVIDE";

export function isZeroNumber(text: string): boolean {
  return NUMBER_TEXT.test(text.trim()) && Number(text.trim()) === 0;
}

function fieldProblem(label: string, campoId: string, op: CalculatedOperation, fields: readonly CalculableField[]): string | null {
  if (!campoId) {
    return `${label}: elige un campo.`;
  }

  return eligibleFields(op, fields).some((field) => field.campo_id === campoId) ? null : `${label}: el campo elegido no es válido para esta operación.`;
}

// Mensajes para el usuario; lista vacia = el borrador se puede enviar (el backend vuelve a validar todo).
export function validateDraft(draft: FormulaDraft, fields: readonly CalculableField[]): string[] {
  const problems: string[] = [];
  const push = (message: string | null) => {
    if (message) {
      problems.push(message);
    }
  };

  switch (draft.op) {
    case "AGE":
    case "YEARS_MONTHS":
    case "DATE_DIFF": {
      push(fieldProblem(draft.op === "AGE" ? "Campo origen" : "Fecha inicial", draft.source, draft.op, fields));

      if (draft.reference) {
        push(fieldProblem(draft.op === "AGE" ? "Fecha de referencia" : "Fecha final", draft.reference, draft.op, fields));

        if (draft.reference === draft.source) {
          problems.push("Elige dos campos distintos.");
        }
      }

      break;
    }

    case "CONCAT": {
      const fieldParts = draft.parts.filter((part) => part.kind === "field");

      if (draft.parts.length < MIN_CONCAT_PARTS || draft.parts.length > MAX_CONCAT_PARTS) {
        problems.push(`Usa entre ${MIN_CONCAT_PARTS} y ${MAX_CONCAT_PARTS} partes.`);
      }

      if (fieldParts.length < 2) {
        problems.push("Elige al menos dos campos.");
      }

      draft.parts.forEach((part, index) => {
        if (part.kind === "field") {
          push(fieldProblem(`Parte ${index + 1}`, part.campoId, "CONCAT", fields));
        }
      });

      break;
    }

    default: {
      const operands = [draft.left, draft.right];

      operands.forEach((operand, index) => {
        const label = index === 0 ? "Primer operando" : "Segundo operando";

        if (operand.kind === "field") {
          push(fieldProblem(label, operand.campoId, draft.op, fields));
        } else if (!NUMBER_TEXT.test(operand.text.trim())) {
          problems.push(`${label}: escribe un número válido (hasta 29 enteros y 9 decimales).`);
        }
      });

      if (operands.every((operand) => operand.kind === "number")) {
        problems.push("Usa al menos un campo: no se pueden operar dos valores fijos.");
      }

      if (draft.op === "DIVIDE" && draft.right.kind === "number" && isZeroNumber(draft.right.text)) {
        problems.push("El divisor no puede ser cero.");
      }
    }
  }

  return problems;
}

// --- formula a enviar y tipo a mostrar --------------------------------------------------------------------------------

// Arma la formula del contrato a partir de un borrador YA validado.
export function buildFormula(draft: FormulaDraft): EditableFormula {
  switch (draft.op) {
    case "AGE":
    case "YEARS_MONTHS":
    case "DATE_DIFF": {
      const args: FieldOperand[] = [{ field: draft.source }];

      if (draft.reference) {
        args.push({ field: draft.reference });
      }

      return draft.timezone ? { v: FORMULA_VERSION, op: draft.op, args, timezone: draft.timezone } : { v: FORMULA_VERSION, op: draft.op, args };
    }

    case "CONCAT":
      return {
        v: FORMULA_VERSION,
        op: "CONCAT",
        args: draft.parts.map((part): FieldOperand | SeparatorOperand => (part.kind === "field" ? { field: part.campoId } : { sep: part.sep })),
        null_as_empty: draft.nullAsEmpty,
      };

    default: {
      const toOperand = (operand: OperandDraft): FieldOperand | NumberOperand =>
        operand.kind === "field" ? { field: operand.campoId } : { number: operand.text.trim() };

      return { v: FORMULA_VERSION, op: draft.op, args: [toOperand(draft.left), toOperand(draft.right)] };
    }
  }
}

// El backend normaliza el literal ("2.0" -> "2"): un valor sin parte decimal distinta de cero es entero.
function isIntegerLiteral(text: string): boolean {
  const trimmed = text.trim();

  return NUMBER_TEXT.test(trimmed) && (!trimmed.includes(".") || /^-?[0-9]+\.0+$/.test(trimmed));
}

// Tipo resultante SOLO para mostrarlo (solo lectura): el servidor lo vuelve a inferir y manda. null = todavia no se puede saber (faltan operandos).
export function resultTypeOf(draft: FormulaDraft, fields: readonly CalculableField[]): CalculatedResultType | null {
  switch (draft.op) {
    case "AGE":
    case "DATE_DIFF":
      return "INT64";

    case "YEARS_MONTHS":
    case "CONCAT":
      return "STRING";

    case "DIVIDE":
      return "NUMERIC";

    default: {
      let integer = true;

      for (const operand of [draft.left, draft.right]) {
        if (operand.kind === "field") {
          const field = fields.find((item) => item.campo_id === operand.campoId);

          if (!field) {
            return null;
          }

          integer = integer && field.tipo.toUpperCase() === "INT64";
        } else {
          if (!NUMBER_TEXT.test(operand.text.trim())) {
            return null;
          }

          integer = integer && isIntegerLiteral(operand.text);
        }
      }

      return integer ? "INT64" : "NUMERIC";
    }
  }
}

// Resumen legible de una formula existente (solo ADMIN la recibe): "Edad desde fecha: FECHA_NACIMIENTO".
export function formulaSummary(formula: CalculatedFormula, nameOf: (campoId: string) => string): string {
  if (formula.op === "LOOKUP") {
    return `Trae un dato de otro catálogo comparando ${nameOf(formula.args[0].field)}`;
  }

  const label = OPERATION_LABELS[formula.op];

  if (formula.op === "CONCAT") {
    const text = formula.args.map((arg) => ("field" in arg ? nameOf(arg.field) : `"${arg.sep}"`)).join(" + ");

    return `${label}: ${text}`;
  }

  if (formula.op === "AGE" || formula.op === "YEARS_MONTHS" || formula.op === "DATE_DIFF") {
    const [first, second] = formula.args;

    return `${label}: ${nameOf(first.field)}${second ? ` → ${nameOf(second.field)}` : " → hoy"}`;
  }

  const symbol = { ADD: "+", SUBTRACT: "−", MULTIPLY: "×", DIVIDE: "÷" }[formula.op];
  const operand = (arg: FieldOperand | NumberOperand) => ("field" in arg ? nameOf(arg.field) : arg.number);

  return `${label}: ${operand(formula.args[0])} ${symbol} ${operand(formula.args[1])}`;
}

// --- registros e importacion -----------------------------------------------------------------------------------------

// Columnas del archivo de importacion: solo campos normales (los calculados nunca se importan).
export function importableFields<T extends { calculado?: boolean }>(fields: readonly T[]): T[] {
  return capturableFields(fields);
}
