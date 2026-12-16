"""Inicio de sesion por nombre de usuario: nombre + contrasena -> correo, SOLO si la contrasena es correcta.

El navegador inicia despues la sesion con Firebase como en cualquier otro metodo, y el backend aplica la misma cadena de control. Usuario inexistente,
inactivo y contrasena incorrecta responden igual. Intentos acotados en memoria por IP y por nombre (Firebase aplica ademas su propio limite).
"""

from fastapi import HTTPException

from app.services.identity_gateway import identity_gateway
from app.services.user_profile import user_profile_service, validate_username
from app.utils.rate_limit import SlidingWindowLimiter

ATTEMPTS, WINDOW_SECONDS = 8, 900
MSG_INVALID = "Usuario o contraseña incorrectos."


class UsernameLogin:
    def __init__(self, profiles=None, identities=None, users=None, limiter=None):
        self.profiles = profiles or user_profile_service
        self.identities = identities or identity_gateway
        self._users = users
        self.limiter = limiter or SlidingWindowLimiter()

    @property
    def users(self):
        if self._users is None:
            from app.services.access_service import access_service

            self._users = access_service.repo

        return self._users

    def resolve(self, username: str, password: str, ip: str) -> str:
        self.identities.require_password_enabled()
        name = str(username or "").strip().lower()

        for key in (f"ip:{ip}", f"user:{name}"):
            decision = self.limiter.hit(key, ATTEMPTS, WINDOW_SECONDS)

            if not decision.allowed:
                raise HTTPException(status_code=429, detail="Demasiados intentos. Espera unos minutos.",
                                    headers={"Retry-After": str(int(decision.retry_after) + 1)})

        try:
            name = validate_username(name)
        except HTTPException:
            name = None

        def email_of(usuario_id: str):
            user = self.users.get_user(usuario_id)

            return user["email"] if user and user.get("activo") is True else None

        email = self.profiles.email_owner_of_username(name, email_of) if name else None

        # Sin cuenta tambien se consulta al proveedor: el tiempo de respuesta no delata si el nombre existe.
        valid = self.identities.verify_password(email or "sin-cuenta@invalid.example", str(password or ""))

        if not email or not valid:
            raise HTTPException(status_code=401, detail=MSG_INVALID)

        return email


username_login = UsernameLogin()
