import ssl
from ftplib import FTP, FTP_TLS
from io import BytesIO

from app.config import settings


class FTPService:

    def connect(self):
        """Abre la conexion al FTP.

        Por defecto (FTP_SECURITY=tls) usa FTPS explicito (AUTH TLS) validando
        el certificado y el nombre del servidor, y cifra tambien el canal de
        datos (PROT P). FTP_SECURITY=plain conserva el FTP sin cifrar como
        salida de emergencia si el servidor dejara de ofrecer TLS.

        El certificado debe ser valido para FTP_HOST: en el hosting actual
        corresponde a svgs422.serverneubox.com.mx.
        """

        mode = settings.ftp_security.strip().lower()

        if mode not in ("tls", "plain"):
            raise ValueError(
                "FTP_SECURITY debe ser 'tls' o 'plain'"
            )

        if mode == "plain":
            ftp = FTP()
        else:
            ftp = FTP_TLS(context=ssl.create_default_context())

        ftp.connect(
            host=settings.ftp_host,
            port=settings.ftp_port,
            timeout=20
        )

        if mode == "tls":
            ftp.auth()

        ftp.login(
            user=settings.ftp_user,
            passwd=settings.ftp_password
        )

        if mode == "tls":
            ftp.prot_p()

        return ftp

    def list_directory(self, path: str):
        ftp = self.connect()

        try:
            ftp.cwd(path)

            return [
                item for item in ftp.nlst()
                if item not in [".", ".."]
            ]

        finally:
            try:
                ftp.quit()
            except Exception:
                ftp.close()

    def file_exists(
        self,
        path: str,
        filename: str
    ) -> bool:
        ftp = self.connect()

        try:
            ftp.cwd(path)

            files = ftp.nlst()

            return filename in files

        finally:
            try:
                ftp.quit()
            except Exception:
                ftp.close()

    def upload_image(
        self,
        path: str,
        filename: str,
        content: bytes
    ):
        ftp = self.connect()

        try:
            ftp.cwd(path)

            file_stream = BytesIO(content)

            ftp.storbinary(
                f"STOR {filename}",
                file_stream
            )

            return True

        finally:
            try:
                ftp.quit()
            except Exception:
                ftp.close()

    def delete_image(
        self,
        path: str,
        filename: str
    ):
        ftp = self.connect()

        try:
            ftp.cwd(path)

            if filename in ftp.nlst():
                ftp.delete(filename)
                return True

            return False

        finally:
            try:
                ftp.quit()
            except Exception:
                ftp.close()

    def replace_image(
        self,
        path: str,
        filename: str,
        content: bytes
    ):
        ftp = self.connect()

        try:
            ftp.cwd(path)

            if filename in ftp.nlst():
                ftp.delete(filename)

            file_stream = BytesIO(content)

            ftp.storbinary(
                f"STOR {filename}",
                file_stream
            )

            return True

        finally:
            try:
                ftp.quit()
            except Exception:
                ftp.close()

    def rename_file(
        self,
        path: str,
        old_filename: str,
        new_filename: str
    ):
        ftp = self.connect()

        try:
            ftp.cwd(path)

            files = ftp.nlst()

            if old_filename not in files:
                return False

            if new_filename in files:
                raise FileExistsError(
                    f"Ya existe el archivo {new_filename}"
                )

            ftp.rename(
                old_filename,
                new_filename
            )

            return True

        finally:
            try:
                ftp.quit()
            except Exception:
                ftp.close()


ftp_service = FTPService()