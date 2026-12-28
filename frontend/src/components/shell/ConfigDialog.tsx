"use client";

import { KeyRound, Palette, ShieldCheck, SlidersHorizontal, Trash2, UserRound, type LucideIcon } from "lucide-react";
import { usePathname } from "next/navigation";
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";

import AccessPanel from "@/components/access/AccessPanel";
import DeletionRequestsPanel from "@/components/access/DeletionRequestsPanel";
import AppearanceSettings from "@/components/shell/AppearanceSettings";
import PreferencesSettings from "@/components/shell/PreferencesSettings";
import ProfileForm from "@/components/shell/ProfileForm";
import { useShell } from "@/components/shell/ShellContext";
import Modal from "@/components/ui/Modal";
import PendingBadge from "@/components/ui/PendingBadge";
import { useAuth } from "@/context/AuthContext";
import { canSeeAccessMenu } from "@/lib/accessAdmin";
import { badgeAriaLabel, canSeeDeletionRequests, shouldShowBadge } from "@/lib/deletionRequestsBadge";
import { requestLeave } from "@/lib/unsavedChanges";
import { useMyProfile } from "@/lib/useMyProfile";

export type ConfigSection = "perfil" | "seguridad" | "apariencia" | "preferencias" | "accesos" | "solicitudes";

interface SectionItem {
  id: ConfigSection;
  label: string;
  icon: LucideIcon;
}

const PERSONAL: SectionItem[] = [
  { id: "perfil", label: "Mi perfil", icon: UserRound },
  { id: "seguridad", label: "Seguridad", icon: ShieldCheck },
  { id: "apariencia", label: "Apariencia", icon: Palette },
  { id: "preferencias", label: "Preferencias", icon: SlidersHorizontal },
];

const ConfigContext = createContext<{ openConfig: (section?: ConfigSection) => void }>({ openConfig: () => undefined });

export const useConfig = () => useContext(ConfigContext);

// Configuración: ventana sobre la pantalla actual (no navega, así que se conservan página, organización, filtros y selección).
function ConfigDialog({ section, onSection, onClose }: { section: ConfigSection; onSection: (next: ConfigSection) => void; onClose: () => void }) {
  const { appUser } = useAuth();
  const { deletionRequestsCount } = useShell();
  const profile = useMyProfile();
  const [busy, setBusy] = useState(false);

  // Solo lo que el permiso actual autoriza; el backend vuelve a decidirlo en cada llamada.
  const admin: SectionItem[] = [
    ...(canSeeAccessMenu(appUser) ? [{ id: "accesos" as const, label: "Accesos", icon: KeyRound }] : []),
    ...(canSeeDeletionRequests(appUser) ? [{ id: "solicitudes" as const, label: "Solicitudes de borrado", icon: Trash2 }] : []),
  ];
  const groups = [{ title: "Personal", items: PERSONAL }, ...(admin.length ? [{ title: "Administración", items: admin }] : [])];
  const current = groups.flatMap((group) => group.items).find((item) => item.id === section) ?? PERSONAL[0];

  function renderContent() {
    switch (current.id) {
      case "perfil":
      case "seguridad":
        return profile && appUser ? (
          <ProfileForm key={current.id} section={current.id} profile={profile} userId={appUser.usuario_id} onClose={onClose} onBusy={setBusy} />
        ) : (
          <p className="text-sm text-muted">Cargando tu perfil...</p>
        );
      case "apariencia":
        return <AppearanceSettings />;
      case "preferencias":
        return <PreferencesSettings />;
      case "accesos":
        return <AccessPanel />;
      case "solicitudes":
        return <DeletionRequestsPanel />;
    }
  }

  return (
    <Modal open size="panel" title="Configuración" busy={busy} onClose={() => requestLeave(onClose)}>
      <div className="flex h-full min-h-0 flex-col gap-4 md:flex-row md:gap-6">
        {/* Escritorio: columna; móvil: fila que se desliza. */}
        <nav aria-label="Secciones de configuración" className="relative flex shrink-0 gap-1 overflow-x-auto border-b border-line pb-2 md:w-56 md:flex-col md:gap-4 md:overflow-y-auto md:border-b-0 md:border-r md:pb-0 md:pr-3">
          {groups.map((group) => (
            <div key={group.title} className="flex shrink-0 gap-1 md:flex-col">
              <p className="hidden px-3 text-xs font-semibold uppercase tracking-wider text-muted md:mb-1 md:block">{group.title}</p>

              {group.items.map(({ id, label, icon: Icon }) => {
                const active = id === current.id;
                const count = id === "solicitudes" ? deletionRequestsCount : null;

                return (
                  <button
                    key={id}
                    type="button"
                    onClick={(event) => {
                      event.currentTarget.scrollIntoView({ block: "nearest", inline: "nearest" });

                      if (!active) requestLeave(() => onSection(id));
                    }}
                    disabled={busy && !active}
                    aria-current={active ? "page" : undefined}
                    aria-label={shouldShowBadge(count) ? `${label}. ${badgeAriaLabel(count)}` : undefined}
                    data-autofocus={active ? "" : undefined}
                    className={`flex min-h-10 shrink-0 items-center gap-2 whitespace-nowrap rounded-md px-3 text-left text-sm font-medium transition-colors duration-100 disabled:cursor-not-allowed disabled:opacity-50 ${
                      active ? "bg-primary-soft text-primary" : "text-secondary hover:bg-hover hover:text-ink"
                    }`}
                  >
                    <Icon className="h-4 w-4 shrink-0" strokeWidth={1.75} aria-hidden="true" />
                    {label}
                    <PendingBadge count={count} className="ml-auto" />
                  </button>
                );
              })}
            </div>
          ))}
        </nav>

        {/* Único contenedor con desplazamiento: crece solo con el contenido real. */}
        <section aria-labelledby="config-section-title" className="relative flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto overscroll-contain px-0.5">
          <h3 id="config-section-title" className="mb-4 text-base font-semibold text-ink">{current.label}</h3>
          {renderContent()}
        </section>
      </div>
    </Modal>
  );
}

export function ConfigProvider({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [section, setSection] = useState<ConfigSection | null>(null);
  const [seenPath, setSeenPath] = useState(pathname);
  const openConfig = useCallback((next: ConfigSection = "perfil") => setSection(next), []);
  const value = useMemo(() => ({ openConfig }), [openConfig]);

  // Un enlace de la ventana que lleva a otra pantalla la cierra (si había cambios sin guardar, el enlace ya preguntó).
  if (pathname !== seenPath) {
    setSeenPath(pathname);
    setSection(null);
  }

  return (
    <ConfigContext.Provider value={value}>
      {children}

      {section && <ConfigDialog section={section} onSection={setSection} onClose={() => setSection(null)} />}
    </ConfigContext.Provider>
  );
}
