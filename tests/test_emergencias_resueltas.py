"""Pruebas aisladas: SQLite en memoria, sin claves ni conexiones de produccion."""
import json
import os
import unittest
from unittest.mock import patch

os.environ.update({
    "DB_HOST": "127.0.0.1", "DB_PORT": "1", "DB_NAME": "pruebas",
    "DB_USER": "pruebas", "DB_PASSWORD": "solo-pruebas",
    "JWT_SECRETO": "secreto-ficticio-para-pruebas-locales",
    "CRUZ_ROJA_CLAVE": "clave-ficticia-del-panel",
})

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool
import views


class EmergenciasResueltasTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        with self.engine.begin() as conn:
            conn.execute(text("""CREATE TABLE emergencia (
                id TEXT PRIMARY KEY, usuario_id TEXT, latitud REAL, longitud REAL,
                telefono_llamado TEXT, origen TEXT, datos_enviados TEXT, creado_en DATETIME,
                descripcion TEXT, transcripcion TEXT, descrita_en DATETIME,
                estado TEXT, cerrada_en DATETIME, resuelta BOOLEAN NOT NULL DEFAULT 0
            )"""))
            conn.execute(text("""CREATE TABLE mensaje_emergencia (
                emergencia_id TEXT, remitente_tipo TEXT, leido_en DATETIME, tipo TEXT
            )"""))
            conn.execute(text("""INSERT INTO emergencia
                (id, usuario_id, latitud, longitud, telefono_llamado, origen, datos_enviados, creado_en, estado)
                VALUES ('e-1', 'u-1', 25.67, -100.3, '8111111111', 'telefono', :datos, '2026-12-01 12:00:00', 'abierta')
            """), {"datos": json.dumps({"nombre": "Prueba", "alergias": "", "tipo_sangre": None, "contacto": None})})
        self.parche = patch.object(views, "engine", self.engine)
        self.parche.start()
        self.client = TestClient(views.app)
        self.headers = {"Authorization": "Bearer clave-ficticia-del-panel"}

    def tearDown(self):
        self.client.close()
        self.parche.stop()
        self.engine.dispose()

    def cambiar(self, datos, id="e-1"):
        return self.client.patch(f"/emergencias/{id}", json=datos, headers=self.headers)

    def test_cerrar_marca_resuelta_y_conserva_la_fecha_en_un_reintento(self):
        primera = self.cambiar({"estado": "cerrada"})
        self.assertEqual(primera.status_code, 200, primera.text)
        self.assertTrue(primera.json()["resuelta"])
        self.assertEqual(primera.json()["estado"], "cerrada")
        self.assertIsNotNone(primera.json()["cerrada_en"])
        segunda = self.cambiar({"estado": "cerrada"})
        self.assertTrue(segunda.json()["resuelta"])
        self.assertEqual(primera.json()["cerrada_en"], segunda.json()["cerrada_en"])

    def test_reabrir_vuelve_a_pendiente(self):
        self.cambiar({"estado": "cerrada"})
        for estado in ("abierta", "asignada", "en_camino", "atendida"):
            respuesta = self.cambiar({"estado": estado})
            self.assertEqual(respuesta.status_code, 200, respuesta.text)
            self.assertFalse(respuesta.json()["resuelta"])
            self.assertIsNone(respuesta.json()["cerrada_en"])

    def test_marcar_resuelta_cierra_el_chat(self):
        respuesta = self.cambiar({"resuelta": True})
        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertTrue(respuesta.json()["resuelta"])
        self.assertEqual(respuesta.json()["estado"], "cerrada")
        self.assertIsNotNone(respuesta.json()["cerrada_en"])

    def test_regresar_a_la_lista_no_reabre_el_chat(self):
        self.cambiar({"resuelta": True})
        respuesta = self.cambiar({"resuelta": False})
        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertFalse(respuesta.json()["resuelta"])
        self.assertEqual(respuesta.json()["estado"], "cerrada")

    def test_se_respeta_la_decision_explicita_del_panel(self):
        respuesta = self.cambiar({"estado": "cerrada", "resuelta": False})
        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertFalse(respuesta.json()["resuelta"])
        self.assertEqual(respuesta.json()["estado"], "cerrada")

    def test_no_acepta_enteros_ni_textos_como_booleanos(self):
        for valor in (1, 0, "true", "false", None):
            respuesta = self.cambiar({"estado": "cerrada", "resuelta": valor})
            self.assertEqual(respuesta.status_code, 422, respuesta.text)
        with self.engine.connect() as conn:
            fila = conn.execute(text("SELECT estado, resuelta FROM emergencia")).one()
        self.assertEqual(fila.estado, "abierta")
        self.assertFalse(fila.resuelta)

    def test_sin_clave_del_panel_no_modifica_la_emergencia(self):
        for headers in ({}, {"Authorization": "Bearer token-de-paciente"}):
            respuesta = self.client.patch("/emergencias/e-1", json={"estado": "cerrada"}, headers=headers)
            self.assertEqual(respuesta.status_code, 401)
        with self.engine.connect() as conn:
            self.assertFalse(conn.execute(text("SELECT resuelta FROM emergencia")).scalar_one())

    def test_no_inventa_emergencias_ni_acepta_estados_desconocidos(self):
        self.assertEqual(self.cambiar({"estado": "cerrada"}, id="no-existe").status_code, 404)
        self.assertEqual(self.cambiar({"estado": "inventada"}).status_code, 422)
        self.assertEqual(self.cambiar({}).status_code, 422)


if __name__ == "__main__":
    unittest.main()
