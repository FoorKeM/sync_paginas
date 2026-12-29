import unittest
from unittest.mock import patch
from tempfile import TemporaryDirectory
from pathlib import Path
from subprocess import CompletedProcess

import credenciales
import menu


class MenuCredentialTests(unittest.TestCase):
    def test_guardar_credenciales_updates_runtime_values_for_all_modules(self):
        nombres = ("TIVENDO_EMAIL", "TIVENDO_PASSWORD", "MH_EMAIL", "MH_PASSWORD")
        nuevos = ("tv@example.com", "tv-pass", "mh@example.com", "mh-pass")
        with patch("credenciales.guardar_credenciales") as guardar, \
             patch.multiple(credenciales, **dict.fromkeys(nombres, "")), \
             patch.multiple(menu.upload_precios, EMAIL="", PASSWORD=""), \
             patch.multiple(menu.stock_negativo, EMAIL="", PASSWORD=""):
            menu._guardar_credenciales(*nuevos)

            guardar.assert_called_once_with(*nuevos)
            # Las sincronizaciones leen los accesos de credenciales al iniciar sesión.
            self.assertEqual(tuple(getattr(credenciales, n) for n in nombres), nuevos)
            for modulo in (menu.upload_precios, menu.stock_negativo):
                self.assertEqual((modulo.EMAIL, modulo.PASSWORD), nuevos[:2])

    def test_solicitar_apagado_windows_sends_shutdown_command(self):
        with TemporaryDirectory() as tmp, patch("menu.subprocess.run") as run:
            run.return_value = CompletedProcess(
                ["shutdown", "/s", "/f", "/t", "0"],
                0,
                "",
                "",
            )

            ok = menu.solicitar_apagado_windows(Path(tmp) / "auto.log", "2026-08-05 12:00:00")

        self.assertTrue(ok)
        run.assert_called_once_with(
            ["shutdown", "/s", "/f", "/t", "0"],
            capture_output=True,
            text=True,
        )

    def test_solicitar_apagado_windows_logs_failure(self):
        with TemporaryDirectory() as tmp, patch("menu.subprocess.run") as run:
            log = Path(tmp) / "auto.log"
            run.return_value = CompletedProcess(
                ["shutdown", "/s", "/f", "/t", "60"],
                5,
                "",
                "Access denied",
            )

            ok = menu.solicitar_apagado_windows(log, "2026-08-05 12:00:00")

            self.assertFalse(ok)
            self.assertIn("ERROR al pedir apagado: codigo 5 Access denied", log.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
