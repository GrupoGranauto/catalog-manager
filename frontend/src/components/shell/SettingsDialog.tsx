"use client";

import { Moon, Sun, type LucideIcon } from "lucide-react";

import Modal from "@/components/ui/Modal";
import { THEMES, type Theme } from "@/lib/theme";
import { useTheme } from "@/lib/useTheme";

const OPTIONS: Record<Theme, { label: string; icon: LucideIcon }> = {
  light: { label: "Claro", icon: Sun },
  dark: { label: "Oscuro", icon: Moon },
};

// Ajustes: por ahora una sola configuración, el tema (claro/oscuro). Es una preferencia de este navegador; no toca la organización ni el backend.
export default function SettingsDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { theme, setTheme } = useTheme();

  return (
    <Modal open={open} title="Ajustes" onClose={onClose}>
      <section>
        <h3 className="text-sm font-semibold text-ink">Apariencia</h3>

        <p id="theme-label" className="mt-3 text-sm text-muted">
          Tema
        </p>

        <div role="radiogroup" aria-labelledby="theme-label" className="mt-2 grid grid-cols-2 gap-2">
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
                className={`flex items-center justify-center gap-2 rounded-lg border px-3 py-2.5 text-sm font-medium transition ${
                  selected
                    ? "border-primary bg-primary-soft text-primary"
                    : "border-line bg-surface text-ink hover:bg-hover"
                }`}
              >
                <Icon className="h-4 w-4" aria-hidden="true" />
                {label}
              </button>
            );
          })}
        </div>
      </section>
    </Modal>
  );
}
