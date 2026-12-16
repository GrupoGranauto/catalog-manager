"""E3 / P2: las mismas operaciones contra un servidor FTPS LOCAL real (ftplib, TLS verificado, PROT P) con cortes de conexion en cada orden que escribe. BigQuery sigue en memoria. Sin red externa.

    python -m unittest discover -s tests -p "test_image_operations_ftps.py" -v
"""

import ftplib
import socket
import unittest
from unittest import mock

import local_ftps
import test_ftps_transport as certificates
import test_image_operations as base
from test_image_operations import FOLDER, new_key, ops, picture, settings

from app.services import ftp_service as ftp_module

WRITES = ("MKD", "STOR", "SIZE", "RNFR", "RNTO")


class Ftps(base.Base):
    def reset(self):
        super().reset()
        server = getattr(self, "server", None)

        if server is None:
            self.server = server = local_ftps.Server(self.disk)
            self.addCleanup(server.close)

        server.disk, server.drop, server.connections, server.commands, server.size_supported = self.disk, None, 0, [], True

    def setUp(self):
        real_context = ftp_module.tls_context

        def context():
            trusted = real_context()
            trusted.load_verify_locations(cadata=certificates.pem(certificates.CA_CERT).decode())

            return trusted

        def connect(client, host="", port=0, timeout=-999, source_address=None):
            """Doble de FTP.connect: la guardia de la suite sigue bloqueando el real, y este solo sabe abrir 127.0.0.1."""

            self.assertEqual(host, "localhost")
            client.host, client.timeout = host, 1                            # el certificado se comprueba contra este nombre
            client.sock = socket.create_connection(("127.0.0.1", self.server.port), timeout=1)
            client.af = client.sock.family
            client.file = client.sock.makefile("r", encoding=client.encoding)
            client.welcome = client.getresp()

            return client.welcome

        self.real_connect = ftp_module.FTPService.connect.__get__(ftp_module.ftp_service)
        super().setUp()

        for patcher in (
            mock.patch.object(ftp_module, "tls_context", context),
            mock.patch.object(ftplib.FTP, "connect", connect),
            mock.patch.object(settings, "ftp_host", "localhost"),
            mock.patch.object(settings, "ftp_security", "tls"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def connect(self):
        return self.real_connect()

    def drops(self, commands=WRITES):
        for command in commands:
            for after in (False, True):
                yield command, after

    def test_alta_por_ftps_cifrado_en_una_conexion(self):
        self.assertEqual(self.create(new_key())[0], 200)
        self.assertEqual(list(self.photos()), ["ANA.png"])
        self.assertEqual(self.server.connections, 1)                          # la misma comprueba el nombre y publica
        self.assertIn("PROT", self.server.commands)

    def test_conexion_que_el_servidor_cerro_mientras_se_reservaba(self):
        for expired in (False, True):
            with self.subTest(expired=expired):
                self.reset()
                real = base.journal.reserve

                def reserve(operation, seat=None):
                    if not expired:
                        self.server.drop = ("NOOP", False)          # corta en la comprobacion previa a publicar

                    return real(operation, seat)

                with mock.patch.object(base.journal, "reserve", reserve), mock.patch.object(base.storage, "REUSE_SECONDS", -1 if expired else 20):
                    self.assertEqual(self.create(new_key())[0], 200)

                self.assertEqual((self.server.connections, list(self.photos())), (2, ["ANA.png"]))

    def test_servidor_sin_size_comprueba_el_contenido(self):
        self.server.size_supported = False
        self.assertEqual(self.create(new_key())[0], 200)
        self.assertEqual(list(self.photos()), ["ANA.png"])

    def test_nombre_con_acentos_y_espacios(self):
        self.assertEqual(self.create(new_key(), name="JOSÉ NUÑEZ 1")[0], 200)
        self.assertEqual(len(self.photos()), 1)

    def test_alta_cortada_en_cada_orden_se_resuelve_con_la_misma_clave_o_se_limpia(self):
        for retry in (True, False):
            for command, after in self.drops():
                with self.subTest(command=command, after=after, retry=retry):
                    self.reset()
                    self.disk.files[FOLDER + "AJENA.png"] = b"ajena"
                    self.server.drop = (command, after)
                    key = new_key()
                    self.assertIn(self.create(key)[0], (200, 503))
                    self.later()

                    if retry:
                        self.assertEqual(self.create(key)[0], 200)
                        self.assertEqual((len(self.bq.records), len(self.bq.audit)), (1, 1))

                    for _ in range(2):
                        self.later()
                        ops.sweep()

                    self.assertEqual(set(self.photos()), {"AJENA.png"} | {r["FOTO"] for r in self.bq.records.values()})
                    self.assertEqual(self.photos()["AJENA.png"], b"ajena")

    def test_reemplazo_cortado_en_cada_orden_nunca_pierde_la_foto(self):
        for filename, kind in (("y.png", "PNG"), ("y.jpg", "JPEG")):
            for command, after in self.drops():
                with self.subTest(filename=filename, command=command, after=after):
                    self.reset()
                    self.seed()
                    self.server.drop = (command, after)
                    self.assertIn(self.upload(picture("blue", kind), filename)[0], (200, 503))

                    for _ in range(3):
                        self.later()
                        ops.sweep()

                    self.assertEqual(list(self.photos()), [self.bq.records["r1"]["FOTO"]])
                    self.assertIn(b"anterior", [*self.photos().values(), *self.trash()])
                    self.assertTrue(set(self.states()) <= {"COMMITTED", "ABORTED"}, self.states())

    def test_renombrado_cortado_en_cada_orden(self):
        for command, after in self.drops(("RNFR", "RNTO")):
            with self.subTest(command=command, after=after):
                self.reset()
                self.seed()
                self.server.drop = (command, after)
                status, body = self.request("PUT", "/catalogs/c1/records/r1", body={"NOMBRE": "EVA"})
                self.assertEqual((status, body.get("image_rename")), (200, "pending"))

                for _ in range(2):
                    self.later()
                    ops.sweep()

                self.assertEqual((self.photos(), self.bq.records["r1"]["FOTO"]), ({"EVA.png": b"anterior"}, "EVA.png"))

    def test_seis_altas_simultaneas_por_ftps(self):
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(6) as pool:
            results = list(pool.map(lambda n: self.create(new_key(), name=f"P{n}"), range(6)))

        self.assertEqual([status for status, _ in results], [200] * 6)
        self.assertEqual((len(self.bq.records), len(self.photos())), (6, 6))


if __name__ == "__main__":
    unittest.main()
