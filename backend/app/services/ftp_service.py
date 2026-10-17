from ftplib import FTP
from io import BytesIO

from app.config import settings


class FTPService:

    def connect(self):
        ftp = FTP()

        ftp.connect(
            host=settings.ftp_host,
            port=settings.ftp_port,
            timeout=20
        )

        ftp.login(
            user=settings.ftp_user,
            passwd=settings.ftp_password
        )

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