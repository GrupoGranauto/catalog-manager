import Image from "next/image";

// Avatar de usuario (AI DS: Header y Sidebar). Sin foto, el sistema usa el isotipo oficial sobre `ai-avatar-bg`, NUNCA iniciales. Aquí no hay foto: la CSP (`img-src 'self' blob:`) no
// admite imágenes remotas como la de la cuenta de Google y el backend no guarda ninguna, así que siempre se dibuja el isotipo blanco (asset oficial de public/brand).
export default function UserAvatar({ className = "h-8 w-8" }: { className?: string }) {
  return (
    <span aria-hidden="true" className={`flex shrink-0 items-center justify-center rounded-full bg-avatar ${className}`}>
      <Image
        src="/brand/auto-insights-icon-white.png"
        alt=""
        width={512}
        height={452}
        unoptimized
        className="h-auto w-[55%]"
      />
    </span>
  );
}
