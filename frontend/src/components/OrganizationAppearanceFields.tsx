"use client";

import FormField, { inputClass } from "@/components/ui/FormField";
import OrgAvatar from "@/components/ui/OrgAvatar";
import SectionCard from "@/components/ui/SectionCard";
import { btnSecondary, btnSmall } from "@/components/ui/buttons";
import { DEFAULT_ICON_BACKGROUND, DEFAULT_ICON_TEXT, isValidHex, normalizeHex, resolveIconColors } from "@/lib/orgColors";

export const MSG_INVALID_COLOR = "Usa el formato #RRGGBB (por ejemplo #C3002F).";

// Un color: selector nativo + campo hexadecimal, sincronizados. Un valor que no sea exactamente #RRGGBB se marca y bloquea el guardado (el backend lo vuelve a validar).
function ColorField({
  id,
  label,
  value,
  fallback,
  onChange,
}: {
  id: string;
  label: string;
  value: string;
  fallback: string;
  onChange: (next: string) => void;
}) {
  const valid = isValidHex(value);

  return (
    <FormField label={label} htmlFor={`${id}_hex`} error={valid ? null : MSG_INVALID_COLOR}>
      <div className="flex items-center gap-2">
        <input
          id={id}
          type="color"
          aria-label={`${label} (selector de color)`}
          value={normalizeHex(value) ?? fallback}
          onChange={(event) => onChange(event.target.value.toUpperCase())}
          className="h-10 w-12 shrink-0 cursor-pointer rounded-lg border border-line bg-surface p-1"
        />

        <input
          id={`${id}_hex`}
          type="text"
          inputMode="text"
          maxLength={7}
          spellCheck={false}
          autoComplete="off"
          value={value}
          aria-invalid={!valid}
          onChange={(event) => onChange(event.target.value)}
          className={`${inputClass} font-mono uppercase`}
        />
      </div>
    </FormField>
  );
}

// Subsección «Apariencia» de Configurar organización: colores del icono (fondo y letras). No guarda por sí sola: el padre los envía con el Guardar de siempre.
export default function OrganizationAppearanceFields({
  name,
  background,
  text,
  onBackgroundChange,
  onTextChange,
}: {
  name: string;
  background: string;
  text: string;
  onBackgroundChange: (next: string) => void;
  onTextChange: (next: string) => void;
}) {
  const preview = resolveIconColors({ color_icono_fondo: background, color_icono_texto: text });

  return (
    <SectionCard title="Apariencia" description="Colores del icono de la organización: tarjetas de Organizaciones y menú lateral contraído.">
      <div className="grid gap-5 sm:grid-cols-2">
        <ColorField id="color_icono_fondo" label="Color del icono" value={background} fallback={DEFAULT_ICON_BACKGROUND} onChange={onBackgroundChange} />

        <ColorField id="color_icono_texto" label="Color de las letras" value={text} fallback={DEFAULT_ICON_TEXT} onChange={onTextChange} />
      </div>

      <div className="mt-5 flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-4">
          <span className="text-sm font-medium text-ink">Vista previa</span>

          <OrgAvatar organization={{ nombre: name || "Organización", color_icono_fondo: preview.background, color_icono_texto: preview.text }} size="lg" />
        </div>

        <button
          type="button"
          onClick={() => {
            onBackgroundChange(DEFAULT_ICON_BACKGROUND);
            onTextChange(DEFAULT_ICON_TEXT);
          }}
          className={`${btnSecondary} ${btnSmall}`}
        >
          Restablecer colores
        </button>
      </div>
    </SectionCard>
  );
}
