"""H-ORDEN: el primer error es el del primer campo en el orden configurado, contando la llave y las referencias. Sin red."""

import unittest

from test_reference_stage2_latency import INSERT, origin, plan

from app.services import reference_guard as rg
from app.services import reference_keys as rk

FIRST = rg.RefField("f0", "antes", "STRING", origin(1), orden=1)
KEY = rg.KeyField("campo-1", "clave", "STRING", True, orden=2)
LAST = rg.RefField("f2", "despues", "STRING", origin(2), orden=3)
ORDERED = ["ref_read", "ref_found", "ref_unique", "ref_active", "origin_read", "origin_unique", "origin_reserved"]


def kinds(script):
    return [spec["kind"] for _, spec in script.steps]


class ScriptOrder(unittest.TestCase):
    def test_referencia_anterior_llave_y_referencia_posterior(self):
        keyed = plan(key=KEY, refs=[FIRST, LAST])
        normalized = {"campo-1": "A", "f0": "B", "f2": "C"}

        for build in (rg.insert_script, rg.update_script):
            with self.subTest(build=build.__name__):
                script = build(keyed, normalized, "@registro_id", INSERT)
                found = [kind for kind in kinds(script) if kind in ORDERED]

                self.assertEqual(found[:6], ORDERED[:6])
                self.assertEqual(found[-4:], ["ref_read", "ref_found", "ref_unique", "ref_active"])
                self.assertLess(max(i for i, kind in enumerate(kinds(script)) if kind.startswith(("ref_", "origin_"))), kinds(script).index("write"))
                self.assertEqual({p.name: p.value for p in script.params if p.name.startswith("ref_v")}, {"ref_v0": "B", "ref_v1": "C"})

    def test_sin_referencias_anteriores_la_llave_va_primero(self):
        script = rg.insert_script(plan(key=KEY, refs=[LAST]), {"campo-1": "A", "f2": "C"}, "@registro_id", INSERT)

        self.assertLess(kinds(script).index("origin_read"), kinds(script).index("ref_read"))


class InputOrder(unittest.TestCase):
    def test_el_primer_valor_rechazado_es_el_del_primer_campo(self):
        keyed = plan(key=KEY, refs=[FIRST, LAST])

        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            rg.clean_input(keyed, {"antes": "x" * 400, "clave": ""}, creating=True)

        self.assertEqual(caught.exception.code, rk.REFERENCE_VALUE_INVALID)

        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            rg.clean_input(keyed, {"clave": "", "despues": "x" * 400}, creating=True)

        self.assertEqual(caught.exception.code, rk.REFERENCE_KEY_REQUIRED)


if __name__ == "__main__":
    unittest.main()
