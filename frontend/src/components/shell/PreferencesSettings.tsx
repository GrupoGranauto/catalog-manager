"use client";

import { useShell } from "@/components/shell/ShellContext";
import { useMyProfile } from "@/lib/useMyProfile";

// Preferencias que ya existen y se guardan solas. Aquí solo se muestran o se dice dónde se cambian: no hay parámetros nuevos.
export default function PreferencesSettings() {
  const { organizationNames } = useShell();
  const lastId = useMyProfile()?.ultima_organizacion_id;
  const lastOrganization = lastId ? organizationNames[lastId] : undefined;
  const items = [
    { title: "Última organización", value: lastOrganization ?? "Sin registrar", help: "Se recuerda al entrar en una organización y se muestra primero en Inicio." },
    { title: "Filtros guardados", value: "Por catálogo", help: "Los filtros personales y el predeterminado se administran en la tabla de registros de cada catálogo." },
    { title: "Vistas", value: "Automáticas", help: "La tabla y la lista de usuarios recuerdan la búsqueda y la página al regresar." },
    { title: "Menú lateral", value: "En este navegador", help: "Se contrae o expande con el botón del encabezado (en escritorio)." },
  ];

  return (
    <dl className="max-w-xl divide-y divide-line">
      {items.map((item) => (
        <div key={item.title} className="py-3 first:pt-0">
          <dt className="flex flex-wrap justify-between gap-2 text-sm font-semibold text-ink">
            {item.title}
            <span className="font-normal text-secondary">{item.value}</span>
          </dt>
          <dd className="mt-1 text-sm text-muted">{item.help}</dd>
        </div>
      ))}
    </dl>
  );
}
