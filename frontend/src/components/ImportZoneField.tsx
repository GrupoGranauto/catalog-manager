import FormField, { inputClass } from "@/components/ui/FormField";
import { SOURCE_ZONES } from "@/lib/importZone";

// MOT-03: solo se muestra cuando el servidor pide la zona de origen. Sin opcion preseleccionada.
export default function ImportZoneField({ value, disabled, onChange }: { value: string; disabled?: boolean; onChange: (zone: string) => void }) {
  return (
    <div data-import-zone>
      <FormField label="Zona de origen" htmlFor="zona_origen" required hint="Se aplica solo a las fechas y horas sin desfase. Las exportaciones de esta aplicación descargadas antes de esta actualización están en UTC; las actuales, en hora de Hermosillo.">
        <select id="zona_origen" aria-required="true" value={value} disabled={disabled} onChange={(event) => onChange(event.target.value)} className={inputClass}>
          <option value="" disabled>Seleccionar zona de origen</option>
          {SOURCE_ZONES.map((zone) => (
            <option key={zone.value} value={zone.value}>{zone.label}</option>
          ))}
        </select>
      </FormField>
    </div>
  );
}
