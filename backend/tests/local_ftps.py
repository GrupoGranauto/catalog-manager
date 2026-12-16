"""Servidor FTPS explicito (AUTH TLS + PROT P) minimo en 127.0.0.1 sobre el disco en memoria de image_operations_world. Solo para pruebas: habla de verdad con ftplib, con TLS en el canal de control
y en el de datos. `drop` corta la conexion al recibir una orden (antes o despues de aplicarla)."""

import socket
import ssl
import tempfile
import threading
from pathlib import Path

import test_ftps_transport as certificates


class Server:
    def __init__(self, disk):
        self.idle_seconds = 2                        # inactividad tras la que se cierra una conexion
        self.disk, self.drop, self.commands, self.connections, self.size_supported = disk, None, [], 0, True
        key, certificate = certificates.leaf("localhost")
        self.directory = tempfile.TemporaryDirectory()
        base = Path(self.directory.name)
        (base / "c.pem").write_bytes(certificates.pem(certificate))
        (base / "k.pem").write_bytes(certificates.key_pem(key))
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(base / "c.pem", base / "k.pem")
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self.sock.close()
        self.directory.cleanup()

    def _accept(self):
        while True:
            try:
                connection, _ = self.sock.accept()
            except OSError:
                return

            self.connections += 1
            threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

    def _serve(self, connection):
        try:
            _Session(self, connection).run()
        except (OSError, ssl.SSLError, ValueError):
            pass
        finally:
            connection.close()


class _Session:
    def __init__(self, server, connection):
        connection.settimeout(server.idle_seconds)
        self.server, self.disk, self.control, self.folder, self.source, self.passive, self.private = server, server.disk, connection, "/", None, None, False

    def reply(self, text):
        self.control.sendall(text.encode() + b"\r\n")

    def lines(self):
        buffer = b""

        while True:
            chunk = self.control.recv(4096)

            if not chunk:
                return

            buffer += chunk

            while b"\r\n" in buffer:
                line, buffer = buffer.split(b"\r\n", 1)
                yield line.decode("utf-8")

    def path(self, name):
        return name if name.startswith("/") else self.folder + name

    def data(self):
        connection, _ = self.passive.accept()
        self.passive.close()

        return self.server.context.wrap_socket(connection, server_side=True)

    def run(self):
        self.reply("220 listo")
        lines = self.lines()

        for line in lines:
            command, _, argument = line.partition(" ")
            command = command.upper()
            self.server.commands.append(command)
            drop = self.server.drop if self.server.drop and self.server.drop[0] == command else None

            if drop and not drop[1]:
                self.server.drop = None
                return

            if command == "AUTH":
                self.reply("234 adelante")
                self.control = self.server.context.wrap_socket(self.control, server_side=True)
                lines_tls = self.lines()
                # El resto de la sesion va cifrado.
                return self._rest(lines_tls)

            self.reply("530 se exige TLS")

    def _rest(self, lines):
        for line in lines:
            command, _, argument = line.partition(" ")
            command = command.upper()
            self.server.commands.append(command)
            drop = self.server.drop if self.server.drop and self.server.drop[0] == command else None

            if drop and not drop[1]:
                self.server.drop = None
                return

            if drop:
                self.server.drop, self.reply = None, lambda text: None          # se aplica, pero la respuesta nunca llega

            getattr(self, f"do_{command.lower()}", self.unknown)(argument)

            if drop or command == "QUIT":
                return

    def unknown(self, _):
        self.reply("502 no admitido")

    def do_user(self, _):
        self.reply("331 clave")

    def do_pass(self, _):
        self.reply("230 dentro")

    def do_pbsz(self, _):
        self.reply("200 ok")

    def do_prot(self, argument):
        self.private = argument == "P"
        self.reply("200 ok")

    def do_type(self, _):
        self.reply("200 ok")

    def do_noop(self, _):
        self.reply("200 ok")

    def do_quit(self, _):
        self.reply("221 adios")

    def do_pwd(self, _):
        self.reply(f'257 "{self.folder}"')

    def do_cwd(self, argument):
        folder = self.path(argument).rstrip("/") + "/"

        if folder not in self.disk.folders:
            return self.reply("550 no existe")

        self.folder = folder
        self.reply("250 ok")

    def do_epsv(self, _):
        self.unknown(_)

    def do_pasv(self, _):
        assert self.private
        self.passive = socket.create_server(("127.0.0.1", 0))
        self.passive.settimeout(2)
        port = self.passive.getsockname()[1]
        self.reply(f"227 ok (127,0,0,1,{port >> 8},{port & 255})")

    def send(self, content):
        self.reply("150 va")

        with self.data() as channel:
            channel.sendall(content)
            self._finish(channel)

        self.reply("226 listo")

    @staticmethod
    def _finish(channel):
        try:
            channel.unwrap()
        except (OSError, ssl.SSLError):
            pass

    def do_nlst(self, argument):
        with self.disk.lock:
            names = self.disk.listing(self.path(argument).rstrip("/") + "/" if argument else self.folder)

        self.send("".join(f"{name}\r\n" for name in names).encode("utf-8"))

    def do_retr(self, argument):
        content = self.disk.files.get(self.path(argument))

        if content is None:
            self.passive.close()
            return self.reply("550 no existe")

        self.send(content)

    def do_stor(self, argument):
        self.reply("150 va")
        content = b""

        with self.data() as channel:
            while chunk := channel.recv(65536):
                content += chunk

            self._finish(channel)

        self.disk.files[self.path(argument)] = content
        self.reply("226 listo")

    def do_size(self, argument):
        if not self.server.size_supported:
            return self.reply("502 no admitido")

        content = self.disk.files.get(self.path(argument))
        self.reply("550 no existe" if content is None else f"213 {len(content)}")

    def do_mkd(self, argument):
        self.disk.folders.add(self.path(argument).rstrip("/") + "/")
        self.reply(f'257 "{argument}"')

    def do_rnfr(self, argument):
        self.source = self.path(argument)
        self.reply("350 sigue" if self.source in self.disk.files else "550 no existe")

    def do_rnto(self, argument):
        with self.disk.lock:
            self.disk.files[self.path(argument)] = self.disk.files.pop(self.source)          # como el protocolo: sobrescribe sin avisar

        self.reply("250 listo")
