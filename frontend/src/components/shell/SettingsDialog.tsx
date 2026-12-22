"use client";

import { Monitor, Moon, Sun, type LucideIcon } from "lucide-react";

import Modal from "@/components/ui/Modal";
import { THEMES, type Theme } from "@/lib/theme";
import { useTheme } from "@/lib/useTheme";

const OPTIONS: Record<Theme, { label: string; icon: LucideIcon }> = {
  light: { label: "Claro", icon: Sun },
  dark: { label: "Oscuro", icon: Moon },
  system: { label: "Sistema", icon: Monitor },
};

// Ajustes: por ahora una sola configuración, el tema (claro/oscuro/sistema). Es la preferencia de cada persona en este navegador; no toca la organización ni el backend.
export default function SettingsDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { theme, setTheme } = useTheme();

  return (
    <Modal open={open} title="Ajustes" onClose={onClose}>
      <section>
        <h3 className="text-sm font-semibold text-ink">Apariencia</h3>

        <p id="theme-label" className="mt-3 text-sm text-muted">
          Tema
        </p>

        <div role="radiogroup" aria-labelledby="theme-label" className="mt-2 grid grid-cols-3 gap-2">
          {THEMES.map((option) => {
            const { label, icon: Icon } = OPTIONS[option];
            const selected = theme === option;

            return (
              <button
                key={option}
                type="button"
                role="radio"
                aria-checked={selected}
                data-autofocus={selected ? "" : undefined}
                onClick={() => setTheme(option)}
                className={`flex items-center justify-center gap-2 min-h-10 rounded-md border px-3 text-sm font-medium transition-colors duration-100 ${
                  selected
                    ? "border-primary bg-primary-soft text-primary"
                    : "border-line-strong bg-surface text-ink hover:bg-hover"
                }`}
              >
                <Icon className="h-5 w-5" strokeWidth={1.75} aria-hidden="true" />
                {label}
              </button>
            );
          })}
        </div>
      </section>
    </Modal>
  );
}
