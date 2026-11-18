"""Pruebas de PATCH /usuarios/{id}/emergencias/{id} ("Cuéntanos qué pasó") sobre SQLite en memoria.
Llaman a las funciones del endpoint directo, así corren aunque falte el cliente HTTP de pruebas."""

import builtins
import json
import os
import sqlite3
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import Column, DateTime, MetaData, Numeric, String, Table, Text, create_engine, select
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool

USUARIO = "11111111-1111-4111-8111-111111111111"
OTRO = "22222222-2222-4222-8222-222222222222"

# Igual que test_citas: credenciales ficticias, sin leer .env ni abrir la base al importar views.
# No se importa de test_citas porque ese archivo carga el cliente HTTP de pruebas.
if "views" not in globals():
    ABRIR, EXISTE = builtins.open, os.path.exists

    def _abrir(archivo, *args, **kwargs):
        if isinstance(archivo, (str, os.PathLike)) and Path(archivo).name.startswith(".env"):
            raise AssertionError("Las pruebas no pueden leer .env")
        return ABRIR(archivo, *args, **kwargs)

    def _existe(ruta):
        try:
            return False if Path(ruta).name.startswith(".env") else EXISTE(ruta)
        except TypeError:
            return EXISTE(ruta)

    for clave, valor in {
        "DB_HOST": "127.0.0.1", "DB_PORT": "3306", "DB_NAME": "pruebas", "DB_USER": "pruebas",
        "DB_PASSWORD": "pruebas", "VITALIA_PREPARAR_ESQUEMA": "0",
        "JWT_SECRETO": "solo-pruebas-aisladas-no-es-una-clave-real-ni-se-usa-en-ningun-servidor",
    }.items():
        os.environ.setdefault(clave, valor)
    # views.py está una carpeta arriba
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    with (
        patch("os.path.exists", side_effect=_existe),
        patch("builtins.open", side_effect=_abrir),
        patch.object(Engine, "connect", side_effect=AssertionError("Conexion durante import")),
        patch.object(Engine, "begin", side_effect=AssertionError("Transaccion durante import")),
    ):
        import views

EMERGENCIA = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
AJENA = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
CLAVE_PANEL = "clave-del-panel-solo-para-pruebas"


class DescribirEmergenciaTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:", poolclass=StaticPool,
            connect_args={"check_same_thread": False},
        )
        self.addCleanup(self.engine.dispose)
        metadata = MetaData()
        self.emergencias = Table(
            "emergencia", metadata, Column("id", String(36), primary_key=True),
            Column("usuario_id", String(36)), Column("latitud", Numeric(9, 6), nullable=False),
            Column("longitud", Numeric(9, 6), nullable=False), Column("telefono_llamado", String(15), nullable=False),
            Column("origen", String(10)), Column("datos_enviados", Text, nullable=False),
            Column("creado_en", DateTime, nullable=False), Column("descripcion", String(500)),
            Column("transcripcion", Text), Column("descrita_en", DateTime),
        )
        metadata.create_all(self.engine)
        datos = json.dumps({"nombre": "Rosa", "telefono": "8112345678", "alergias": "", "tipo_sangre": None, "contacto": None})
        with self.engine.begin() as conn:
            conn.execute(self.emergencias.insert(), [
                {"id": EMERGENCIA, "usuario_id": USUARIO, "latitud": 25.67, "longitud": -100.31,
                 "telefono_llamado": "14771477", "origen": "telefono", "datos_enviados": datos,
                 "creado_en": datetime(2026, 11, 11, 20, 0, 0)},
                {"id": AJENA, "usuario_id": OTRO, "latitud": 25.67, "longitud": -100.31,
                 "telefono_llamado": "14771477", "origen": "telefono", "datos_enviados": datos,
                 "creado_en": datetime(2026, 11, 11, 20, 5, 0)},
            ])
        self.momento = datetime(2026, 11, 11, 20, 1, 30)

        previos = views.engine, views.ahora, views.CRUZ_ROJA_CLAVE
        views.engine = self.engine
        views.ahora = lambda: self.momento
        views.CRUZ_ROJA_CLAVE = CLAVE_PANEL

        def restaurar():
            views.engine, views.ahora, views.CRUZ_ROJA_CLAVE = previos

        self.addCleanup(restaurar)

    def describir(self, cuerpo, usuario=USUARIO, emergencia=EMERGENCIA, token_de=USUARIO):
        """Regresa (código, cuerpo) como lo haría la API."""
        try:
            return 200, views.describir_emergencia(usuario, emergencia, cuerpo, token_de)
        except views.ErrorAPI as error:
            return error.codigo, None

    def guardada(self, emergencia=EMERGENCIA):
        with self.engine.connect() as conn:
            return conn.execute(select(self.emergencias).where(self.emergencias.c.id == emergencia)).mappings().one()

    def test_la_duena_describe_su_emergencia(self):
        codigo, cuerpo = self.describir({
            "descripcion": "Se cayó en el baño y se golpeó la cabeza.  Está mareada.",
            "transcripcion": "me caí en el baño y me pegué en la cabeza estoy mareada",
        })
        self.assertEqual(codigo, 200)
        cuerpo = views.EmergenciaRespuesta(**cuerpo).model_dump()
        # Los espacios de más se juntan
        self.assertEqual(cuerpo["descripcion"], "Se cayó en el baño y se golpeó la cabeza. Está mareada.")
        self.assertEqual(cuerpo["transcripcion"], "me caí en el baño y me pegué en la cabeza estoy mareada")
        self.assertIsNotNone(cuerpo["descrita_en"])
        self.assertEqual(cuerpo["datos_enviados"]["nombre"], "Rosa")
        self.assertEqual(self.guardada()["descrita_en"], self.momento)

    def test_se_puede_volver_a_describir_y_sin_transcripcion(self):
        self.describir({"descripcion": "Primera", "transcripcion": "uno"})
        codigo, _ = self.describir({"descripcion": "Segunda"})
        self.assertEqual(codigo, 200)
        self.assertEqual(self.guardada()["descripcion"], "Segunda")
        self.assertIsNone(self.guardada()["transcripcion"])

    def test_otra_cuenta_no_puede(self):
        codigo, _ = self.describir({"descripcion": "No es mía"}, token_de=OTRO)
        self.assertEqual(codigo, 403)
        self.assertIsNone(self.guardada()["descripcion"])

    def test_emergencia_de_otra_cuenta_no_se_encuentra(self):
        codigo, _ = self.describir({"descripcion": "Intento"}, emergencia=AJENA)
        self.assertEqual(codigo, 404)
        self.assertIsNone(self.guardada(AJENA)["descripcion"])

    def test_la_ruta_existe_y_pide_token(self):
        rutas = {(ruta.path, metodo) for ruta in views.app.routes for metodo in getattr(ruta, "methods", ())}
        self.assertIn(("/usuarios/{usuario_id}/emergencias/{emergencia_id}", "PATCH"), rutas)
        with self.assertRaises(views.ErrorAPI) as error:
            views.usuario_actual(None)
        self.assertEqual(error.exception.codigo, 401)

    def test_descripcion_vacia_o_muy_larga_se_rechaza(self):
        for cuerpo in ({}, {"descripcion": "   "}, {"descripcion": 5}, {"descripcion": "a" * 501},
                       {"descripcion": "Bien", "transcripcion": "a" * 2001}):
            with self.subTest(cuerpo=cuerpo):
                self.assertEqual(self.describir(cuerpo)[0], 422)
        self.assertIsNone(self.guardada()["descripcion"])

    def test_el_panel_la_ve(self):
        self.describir({"descripcion": "Se cayó y está mareada."})
        por_id = {e["id"]: e for e in views.listar_emergencias()}
        self.assertEqual(por_id[EMERGENCIA]["descripcion"], "Se cayó y está mareada.")
        self.assertIsNone(por_id[AJENA]["descripcion"])


class PanelSinColumnasNuevasTest(unittest.TestCase):
    """Si la API se sube antes de correr sql/descripcion_emergencia.sql, el panel no se cae."""

    def test_lista_con_las_columnas_de_antes(self):
        engine = create_engine("sqlite+pysqlite:///:memory:", poolclass=StaticPool,
                               connect_args={"check_same_thread": False})
        self.addCleanup(engine.dispose)
        metadata = MetaData()
        tabla = Table(
            "emergencia", metadata, Column("id", String(36), primary_key=True),
            Column("usuario_id", String(36)), Column("latitud", Numeric(9, 6), nullable=False),
            Column("longitud", Numeric(9, 6), nullable=False), Column("telefono_llamado", String(15), nullable=False),
            Column("origen", String(10)), Column("datos_enviados", Text, nullable=False),
            Column("creado_en", DateTime, nullable=False),
        )
        metadata.create_all(engine)
        with engine.begin() as conn:
            conn.execute(tabla.insert(), {
                "id": EMERGENCIA, "usuario_id": USUARIO, "latitud": 25.67, "longitud": -100.31,
                "telefono_llamado": "14771477", "origen": "telefono", "creado_en": datetime(2026, 11, 11, 20, 0, 0),
                "datos_enviados": json.dumps({"nombre": "Rosa", "telefono": None, "alergias": "", "tipo_sangre": None, "contacto": None}),
            })
        previo = views.engine
        views.engine = engine
        self.addCleanup(lambda: setattr(views, "engine", previo))
        with self.assertLogs(level="WARNING"):
            emergencias = views.listar_emergencias()
        self.assertEqual(len(emergencias), 1)
        respuesta = views.EmergenciaRespuesta(**emergencias[0])
        self.assertIsNone(respuesta.descripcion)



class HistorialEnLaEmergenciaTest(unittest.TestCase):
    """El SOS copia el historial completo para que el panel lo despliegue."""

    def setUp(self):
        # PARSE_DECLTYPES hace que la columna DATE regrese una fecha como en MySQL, no texto
        self.engine = create_engine("sqlite+pysqlite:///:memory:", poolclass=StaticPool,
                                    connect_args={"check_same_thread": False, "detect_types": sqlite3.PARSE_DECLTYPES})
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as conn:
            for tabla in (
                "usuario (id TEXT PRIMARY KEY, telefono TEXT, correo TEXT, nombre TEXT, apellido_paterno TEXT,"
                " apellido_materno TEXT, fecha_nacimiento DATE, activo INTEGER)",
                "historial_medico (id TEXT PRIMARY KEY, usuario_id TEXT, tipo_sangre TEXT, alergias TEXT, notas TEXT)",
                "enfermedad (id TEXT PRIMARY KEY, titulo TEXT, activa INTEGER)",
                "usuario_enfermedad (usuario_id TEXT, enfermedad_id TEXT, creado_en DATETIME)",
                "antecedente (id TEXT PRIMARY KEY, historial_id TEXT, descripcion TEXT, creado_en DATETIME)",
                "contacto (id TEXT PRIMARY KEY, usuario_id TEXT, nombre TEXT, telefono TEXT, parentesco TEXT, creado_en DATETIME)",
                "medicina (id TEXT PRIMARY KEY, historial_id TEXT, nombre TEXT, dosis TEXT)",
                "emergencia (id TEXT PRIMARY KEY, usuario_id TEXT, latitud NUMERIC, longitud NUMERIC,"
                " telefono_llamado TEXT, origen TEXT, datos_enviados TEXT, creado_en DATETIME,"
                " descripcion TEXT, transcripcion TEXT, descrita_en DATETIME)",
                "aviso (id TEXT PRIMARY KEY, usuario_id TEXT, titulo TEXT, contenido TEXT, creado_en DATETIME)",
            ):
                conn.exec_driver_sql("CREATE TABLE " + tabla)
            for sql in (
                f"INSERT INTO usuario VALUES ('{USUARIO}', '8112345678', NULL, 'Rosa', 'Garza', NULL, '1951-03-02', 1)",
                f"INSERT INTO historial_medico VALUES ('h1', '{USUARIO}', 'O+', 'Penicilina', 'Usa marcapasos')",
                "INSERT INTO enfermedad VALUES ('diabetes', 'Diabetes', 1), ('cardiaca', 'Enfermedad del corazón', 1)",
                f"INSERT INTO usuario_enfermedad VALUES ('{USUARIO}', 'diabetes', '2026-01-01'),"
                f" ('{USUARIO}', 'cardiaca', '2026-01-02')",
                "INSERT INTO antecedente VALUES ('a1', 'h1', 'Infarto en 2019', '2026-01-01')",
                f"INSERT INTO contacto VALUES ('c1', '{USUARIO}', 'Luis', '8187654321', 'Hijo', '2026-01-01'),"
                f" ('c2', '{USUARIO}', 'Ana', '8111111111', NULL, '2026-01-02')",
                "INSERT INTO medicina VALUES ('m1', 'h1', 'Metformina', '850 mg'), ('m2', 'h1', 'Aspirina', NULL)",
            ):
                conn.exec_driver_sql(sql)
        previos = views.engine, views.ahora
        views.engine = self.engine
        views.ahora = lambda: datetime(2026, 11, 11, 20, 0, 0)
        self.addCleanup(lambda: (setattr(views, "engine", previos[0]), setattr(views, "ahora", previos[1])))

    def test_la_emergencia_trae_el_historial(self):
        cuerpo = {"latitud": 25.67, "longitud": -100.31, "telefono_llamado": "14771477", "origen": "telefono"}
        views.guardar_emergencia(USUARIO, cuerpo)
        datos = views.EmergenciaRespuesta(**views.listar_emergencias()[0]).datos_enviados
        self.assertEqual(datos.nombre, "Rosa Garza")
        self.assertEqual(datos.contacto, "8187654321")
        self.assertEqual(datos.fecha_nacimiento, "1951-03-02")
        self.assertEqual(datos.enfermedades, ["Diabetes", "Enfermedad del corazón"])
        self.assertEqual(datos.antecedentes, ["Infarto en 2019"])
        self.assertEqual(datos.notas, "Usa marcapasos")
        self.assertEqual([(m.nombre, m.dosis) for m in datos.medicinas], [("Aspirina", None), ("Metformina", "850 mg")])
        self.assertEqual([(c.nombre, c.parentesco) for c in datos.contactos], [("Luis", "Hijo"), ("Ana", "")])

    def test_sin_cuenta_y_las_de_antes_no_traen_historial(self):
        views.guardar_emergencia(None, {"latitud": 25.67, "longitud": -100.31, "telefono_llamado": "911"})
        with self.engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO emergencia (id, usuario_id, latitud, longitud, telefono_llamado, datos_enviados, creado_en)"
                f" VALUES ('{EMERGENCIA}', '{USUARIO}', 25.67, -100.31, '911',"
                " '{\"nombre\": \"Rosa\", \"alergias\": \"\", \"tipo_sangre\": null, \"contacto\": null}', '2026-01-01')"
            )
        for fila in views.listar_emergencias():
            datos = views.EmergenciaRespuesta(**fila).datos_enviados
            with self.subTest(usuario=fila["usuario_id"]):
                self.assertIsNone(datos.enfermedades)
                self.assertIsNone(datos.medicinas)
                self.assertIsNone(datos.contactos)


if __name__ == "__main__":
    unittest.main()
