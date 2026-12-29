import unittest

from utils import reintentar_accion


class UtilsTests(unittest.IsolatedAsyncioTestCase):
    async def test_reintentar_accion_retries_until_success(self):
        intentos = {"count": 0}

        async def accion():
            intentos["count"] += 1
            if intentos["count"] < 3:
                raise Exception("todavia no")
            return "ok"

        resultado = await reintentar_accion("accion", accion, intentos=3, espera=0)

        self.assertEqual(resultado, "ok")
        self.assertEqual(intentos["count"], 3)

    async def test_reintentar_accion_raises_last_error(self):
        async def accion():
            raise RuntimeError("ultimo error")

        with self.assertRaisesRegex(RuntimeError, "ultimo error"):
            await reintentar_accion("accion", accion, intentos=2, espera=0)


if __name__ == "__main__":
    unittest.main()
