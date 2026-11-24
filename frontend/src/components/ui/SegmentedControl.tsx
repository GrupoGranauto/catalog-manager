"use client";

import { useRef, type KeyboardEvent, type ReactNode } from "react";

import { nextSegmentIndex, tabStopIndex } from "@/lib/segmentedControl";

export interface SegmentedOption<T extends string> {
  value: T;
  label: ReactNode;
  disabled?: boolean;
}

interface SegmentedControlProps<T extends string> {
  value: T;
  onChange: (value: T) => void;
  options: readonly SegmentedOption<T>[];
  disabled?: boolean;
  // Un grupo necesita nombre accesible: aria-label o aria-labelledby (la etiqueta visible del campo).
  ariaLabel?: string;
  ariaLabelledBy?: string;
  className?: string;
}

// Opciones mutuamente excluyentes (p. ej. Normal | Calculado). Semantica de grupo de radios: role="radiogroup", cada opcion es un boton role="radio" con aria-checked, solo la
// seleccionada entra con Tab y las flechas, Inicio y Fin mueven la seleccion saltando las deshabilitadas. El foco visible es el global (:focus-visible).
// D4 — EXCEPCION SEMANTICA APROBADA: el ejemplo del AI DS usa botones con `aria-pressed`; aqui se conserva `radiogroup`/`radio` porque la interaccion es una seleccion EXCLUSIVA entre
// estados (un grupo de radios anuncia "1 de N" y el teclado de flechas del patron nativo). Solo la presentacion sigue al sistema: pista `bg-hover` de 32 px, opcion activa en superficie
// blanca con `elevation-1`, texto de 13 px Medium; todo con tokens.
export default function SegmentedControl<T extends string>({
  value,
  onChange,
  options,
  disabled = false,
  ariaLabel,
  ariaLabelledBy,
  className = "",
}: SegmentedControlProps<T>) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);

  // Con el grupo deshabilitado todas las opciones lo estan, pero cada una conserva el estado que recibio.
  const states = options.map((option) => ({ disabled: disabled || option.disabled === true }));
  const selected = options.findIndex((option) => option.value === value);
  const tabStop = tabStopIndex(states, selected);

  function handleKeyDown(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const target = nextSegmentIndex(states, index, event.key);

    if (target === null) {
      return;
    }

    event.preventDefault();
    refs.current[target]?.focus();
    onChange(options[target].value);
  }

  return (
    <div
      role="radiogroup"
      aria-label={ariaLabel}
      aria-labelledby={ariaLabelledBy}
      aria-disabled={disabled || undefined}
      className={`inline-flex gap-0.5 rounded-md bg-hover p-0.5 ${className}`.trim()}
    >
      {options.map((option, index) => {
        const isSelected = index === selected;

        return (
          <button
            key={option.value}
            ref={(element) => {
              refs.current[index] = element;
            }}
            type="button"
            role="radio"
            aria-checked={isSelected}
            tabIndex={index === tabStop ? 0 : -1}
            disabled={states[index].disabled}
            onClick={() => {
              if (!isSelected) {
                onChange(option.value);
              }
            }}
            onKeyDown={(event) => handleKeyDown(event, index)}
            className={`inline-flex h-7 items-center justify-center gap-2 rounded px-3 text-[13px] leading-[18px] font-medium transition-colors duration-100 disabled:cursor-not-allowed disabled:opacity-50 ${
              isSelected ? "bg-surface text-ink shadow-ai-1" : "text-secondary hover:text-ink"
            }`}
          >
            {option.label}
          </button>
        );
      })}
    </div>
  );
}
