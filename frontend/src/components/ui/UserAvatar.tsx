import Image from "next/image";

import { photoUrl } from "@/lib/profile";

// Avatar de usuario (AI DS: Header y Sidebar). Sin foto, el sistema usa el isotipo oficial sobre `ai-avatar-bg`, NUNCA iniciales. La foto es la que la persona (o su alta) subio a Catalog
// Manager; nunca la de la cuenta de Google. Se dibuja desde un `blob:` local porque la CSP (`img-src 'self' blob:`) no admite otra cosa.
export default function UserAvatar({ className = "h-8 w-8", photo }: { className?: string; photo?: string | null }) {
  const source = photoUrl(photo);

  return (
    <span aria-hidden="true" className={`flex shrink-0 items-center justify-center overflow-hidden rounded-full bg-avatar ${className}`}>
      {source ? (
        // eslint-disable-next-line @next/next/no-img-element
        <img src={source} alt="" className="h-full w-full object-cover" />
      ) : (
        <Image
          src="/brand/auto-insights-icon-white.png"
          alt=""
          width={512}
          height={452}
          unoptimized
          className="h-auto w-[55%]"
        />
      )}
    </span>
  );
}
