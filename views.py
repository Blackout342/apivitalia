"""API de cuenta, sesión, perfil, historial, contactos, citas, medicinas y emergencias.

La forma del JSON está en models.py. Todos los endpoints están en este archivo.
"""

import json
import logging
import os
import re
import secrets
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

import bcrypt
import jwt
from fastapi import Body, Depends, FastAPI, Header, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import DateTime, bindparam, create_engine, event, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from models import (
    AnuncioRespuesta,
    ChatRespuesta,
    CitaRespuesta,
    ContactoRespuesta,
    EmergenciaRespuesta,
    MedicinaRespuesta,
    MensajeRespuesta,
    SesionRespuesta,
    UsuarioRespuesta,
)
# Solo /docs. /redoc era una segunda página de documentación que nadie usa
app = FastAPI(title="Vitalia", redoc_url=None)


class ErrorAPI(Exception):
    def __init__(self, codigo: int, mensaje: str):
        self.codigo = codigo
        self.mensaje = mensaje


def usuario_desde_token(authorization: str | None, secreto: str, algoritmo: str = "HS256") -> str:
    """Saca el id del usuario de Authorization: Bearer <token>."""
    if not authorization:
        raise ErrorAPI(401, "Falta el token")
    partes = authorization.split(" ", 1)
    if len(partes) != 2 or partes[0].lower() != "bearer" or not partes[1].strip():
        raise ErrorAPI(401, "Falta el token")
    try:
        datos = jwt.decode(partes[1].strip(), secreto, algorithms=[algoritmo])
    except jwt.ExpiredSignatureError:
        raise ErrorAPI(401, "La sesión venció")
    except jwt.PyJWTError:
        raise ErrorAPI(401, "El token no es válido")
    usuario_id = datos.get("sub")
    if not isinstance(usuario_id, str) or not usuario_id:
        raise ErrorAPI(401, "El token no es válido")
    return usuario_id


def exigir_propio(token_id: str, ruta_id: str) -> None:
    """El token solo puede leer y escribir su propia cuenta."""
    if token_id != ruta_id:
        raise ErrorAPI(403, "No tienes acceso a esta cuenta")


def cargar_env() -> None:
    """Lee el archivo .env de esta carpeta. No pisa variables que ya existan."""
    ruta = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.exists(ruta):
        return
    with open(ruta, encoding="utf-8") as origen:
        for linea in origen:
            linea = linea.strip()
            if not linea or linea.startswith("#") or "=" not in linea:
                continue
            clave, valor = linea.split("=", 1)
            os.environ.setdefault(clave.strip(), valor.strip().strip('"').strip("'"))


def requerida(nombre: str) -> str:
    """Falla al arrancar si falta un dato, en vez de conectar con la contraseña vacía."""
    valor = os.environ.get(nombre, "").strip()
    if not valor:
        raise RuntimeError(f"Falta {nombre}.")
    return valor


cargar_env()

# La contraseña y el secreto del token viven en .env, no en el repositorio.
DB_HOST = requerida("DB_HOST")
DB_PORT = requerida("DB_PORT")
DB_NAME = requerida("DB_NAME")
DB_USER = requerida("DB_USER")
DB_PASSWORD = requerida("DB_PASSWORD")
JWT_SECRETO = requerida("JWT_SECRETO")
JWT_ALGORITMO = "HS256"
# Clave del panel de Cruz Roja. Si falta, GET /emergencias no deja pasar a nadie.
CRUZ_ROJA_CLAVE = os.environ.get("CRUZ_ROJA_CLAVE", "").strip()
# Orígenes del panel separados por coma. Solo ellos pueden usar la API desde el navegador.
CORS_ORIGENES = [
    origen.strip()
    for origen in os.environ.get("CORS_ORIGENES", "http://localhost:5500,http://127.0.0.1:5500").split(",")
    if origen.strip()
]
# El panel manda mensajes y anuncios (POST), cierra emergencias (PATCH) y borra anuncios (DELETE)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGENES,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)
TIPOS_SANGRE = {"A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"}

DATABASE_URL = (
    f"mysql+pymysql://{DB_USER}:{quote_plus(DB_PASSWORD)}"
    f"@{DB_HOST}:{DB_PORT}/{DB_NAME}?charset=utf8mb4"
)

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    connect_args={"ssl": {"ssl_disabled": False}, "charset": "utf8mb4"},
)


@event.listens_for(engine, "connect")
def fijar_utc(conexion, _):
    """Las fechas de auditoría se escriben en UTC."""
    cursor = conexion.cursor()
    cursor.execute("SET time_zone = '+00:00'")
    cursor.close()


def ahora() -> datetime:
    """Hora UTC sin zona, que es lo que guarda un DATETIME de MySQL."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def hash_contrasena(contrasena: str) -> str:
    """bcrypt con cost 12. Esto es lo único que se guarda de la contraseña."""
    return bcrypt.hashpw(contrasena.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("utf-8")


def contrasena_coincide(contrasena: str, huella: str) -> bool:
    try:
        return bcrypt.checkpw(contrasena.encode("utf-8"), huella.encode("utf-8"))
    except ValueError:
        return False


# Huella fija para tardar lo mismo cuando el teléfono no existe.
HUELLA_DE_RELLENO = hash_contrasena("vitalia-relleno")


def crear_token(usuario_id: str) -> str:
    """JWT sin tabla de sesión. Dura 7 días y solo trae el id del usuario."""
    expira = datetime.now(timezone.utc) + timedelta(days=7)
    return jwt.encode({"sub": usuario_id, "exp": expira}, JWT_SECRETO, algorithm=JWT_ALGORITMO)


def usuario_actual(authorization: str | None = Header(default=None)) -> str:
    """Lee Authorization: Bearer <token> y regresa el usuario_id del token."""
    return usuario_desde_token(authorization, JWT_SECRETO, JWT_ALGORITMO)


def leer_telefono(valor) -> str:
    """Exactamente 10 dígitos, sin espacios ni lada."""
    if not isinstance(valor, str) or not valor.isdigit() or len(valor) != 10:
        raise ErrorAPI(422, "El teléfono debe tener 10 dígitos")
    return valor


def leer_correo(valor) -> str | None:
    """Vacío se guarda NULL. Si viene texto, tiene que traer @ y un punto."""
    if valor is None:
        return None
    if not isinstance(valor, str):
        raise ErrorAPI(422, "El correo no es válido")
    limpio = valor.strip()
    if limpio == "":
        return None
    if "@" not in limpio or "." not in limpio or len(limpio) > 255:
        raise ErrorAPI(422, "El correo no es válido")
    return limpio


def leer_obligatorio(valor, mensaje_vacio: str, maximo: int, mensaje_largo: str) -> str:
    if not isinstance(valor, str) or not valor.strip():
        raise ErrorAPI(422, mensaje_vacio)
    limpio = valor.strip()
    if len(limpio) > maximo:
        raise ErrorAPI(422, mensaje_largo)
    return limpio


def leer_opcional(valor, maximo: int, mensaje_largo: str) -> str | None:
    """Apellido materno. Vacío o ausente se guarda NULL."""
    if valor is None:
        return None
    if not isinstance(valor, str):
        raise ErrorAPI(422, "El apellido materno no es válido")
    limpio = valor.strip()
    if limpio == "":
        return None
    if len(limpio) > maximo:
        raise ErrorAPI(422, mensaje_largo)
    return limpio


def leer_fecha(valor) -> date:
    if not isinstance(valor, str) or len(valor) != 10:
        raise ErrorAPI(422, "La fecha de nacimiento debe ir como YYYY-MM-DD")
    try:
        nace = datetime.strptime(valor, "%Y-%m-%d").date()
    except ValueError:
        raise ErrorAPI(422, "La fecha de nacimiento debe ir como YYYY-MM-DD")
    if nace.isoformat() != valor or nace > ahora().date():
        raise ErrorAPI(422, "La fecha de nacimiento no puede ser futura")
    return nace


def leer_contrasena(valor) -> str:
    if not isinstance(valor, str) or len(valor) < 6:
        raise ErrorAPI(422, "La contraseña debe tener al menos 6 caracteres")
    if len(valor.encode("utf-8")) > 72:
        raise ErrorAPI(422, "La contraseña es demasiado larga")
    return valor


def leer_sangre(valor) -> str | None:
    if valor is None or valor == "" or valor == "No sé":
        return None
    if not isinstance(valor, str) or valor not in TIPOS_SANGRE:
        raise ErrorAPI(422, "El tipo de sangre no es válido")
    return valor


def leer_texto_libre(valor, mensaje: str) -> str | None:
    if valor is None or valor == "":
        return None
    if not isinstance(valor, str):
        raise ErrorAPI(422, mensaje)
    limpio = valor.strip()
    if limpio == "":
        return None
    if len(limpio) > 60000:
        raise ErrorAPI(422, mensaje)
    return limpio


def leer_ids_enfermedad(valor) -> list[str]:
    if not isinstance(valor, list):
        raise ErrorAPI(422, "Las enfermedades deben ser una lista")
    vistos: list[str] = []
    for item in valor:
        if not isinstance(item, str) or not item.strip():
            raise ErrorAPI(422, "Hay una enfermedad que no existe")
        clave = item.strip()
        if clave not in vistos:
            vistos.append(clave)
    return vistos


def leer_descripciones(valor) -> list[str]:
    """Conserva el texto, incluido el que el usuario escribió libre. Ignora vacíos."""
    if not isinstance(valor, list):
        raise ErrorAPI(422, "Los antecedentes deben ser una lista")
    textos: list[str] = []
    for item in valor:
        if not isinstance(item, str):
            raise ErrorAPI(422, "Hay un antecedente que no es texto")
        limpio = item.strip()
        if limpio:
            textos.append(limpio)
    return textos


def leer_contacto(valor) -> dict | None:
    if valor is None:
        return None
    if not isinstance(valor, dict):
        raise ErrorAPI(422, "El contacto no es válido")
    nombre = leer_obligatorio(
        valor.get("nombre"),
        "El nombre del contacto es obligatorio",
        150,
        "El nombre del contacto es demasiado largo",
    )
    telefono = leer_telefono(valor.get("telefono"))
    parentesco = valor.get("parentesco", "")
    if parentesco is None:
        parentesco = ""
    if not isinstance(parentesco, str):
        raise ErrorAPI(422, "El parentesco no es válido")
    parentesco = parentesco.strip()
    if len(parentesco) > 50:
        raise ErrorAPI(422, "El parentesco es demasiado largo")
    return {"nombre": nombre, "telefono": telefono, "parentesco": parentesco}


def fecha_texto(valor) -> str | None:
    if valor is None:
        return None
    if isinstance(valor, datetime):
        return valor.date().isoformat()
    return valor.isoformat()


def texto_respuesta(valor) -> str:
    """NULL de la base sale como cadena vacía en alergias, notas y correo."""
    return "" if valor is None else valor


def parentesco_respuesta(valor) -> str:
    return "" if valor is None else valor


def traducir_integridad(exc: IntegrityError) -> ErrorAPI:
    mensaje = str(getattr(exc, "orig", exc))
    if "correo" in mensaje:
        return ErrorAPI(409, "Ese correo ya tiene una cuenta")
    return ErrorAPI(409, "Ese número ya tiene una cuenta")


def enfermedades_validas(conn, ids: list[str]) -> None:
    """Solo acepta ids activos del catálogo. Uno desconocido rechaza toda la lista."""
    if not ids:
        return
    params = {f"e{i}": clave for i, clave in enumerate(ids)}
    marcas = ", ".join(f":e{i}" for i in range(len(ids)))
    encontrados = conn.execute(
        text(f"SELECT id FROM enfermedad WHERE activa = 1 AND id IN ({marcas})"),
        params,
    ).scalars().all()
    if set(encontrados) != set(ids):
        raise ErrorAPI(422, "Hay una enfermedad que no existe")


def insertar_enfermedades(conn, usuario_id: str, ids: list[str]) -> None:
    # Un segundo entre filas: el DATETIME no guarda fracciones y así el orden se conserva.
    base = ahora().replace(microsecond=0)
    for indice, clave in enumerate(ids):
        conn.execute(
            text("""
                INSERT INTO usuario_enfermedad (usuario_id, enfermedad_id, creado_en)
                VALUES (:usuario_id, :enfermedad_id, :creado_en)
            """),
            {
                "usuario_id": usuario_id,
                "enfermedad_id": clave,
                "creado_en": base + timedelta(seconds=indice),
            },
        )


def insertar_antecedentes(conn, historial_id: str, descripciones: list[str]) -> None:
    base = ahora().replace(microsecond=0)
    for indice, descripcion in enumerate(descripciones):
        conn.execute(
            text("""
                INSERT INTO antecedente (id, historial_id, descripcion, creado_en, actualizado_en)
                VALUES (:id, :historial_id, :descripcion, :creado_en, :actualizado_en)
            """),
            {
                "id": str(uuid.uuid4()),
                "historial_id": historial_id,
                "descripcion": descripcion,
                "creado_en": base + timedelta(seconds=indice),
                "actualizado_en": base + timedelta(seconds=indice),
            },
        )


def asegurar_historial(conn, usuario_id: str) -> str:
    """Un usuario tiene un solo historial. Si falta al editar, se crea vacío."""
    existente = conn.execute(
        text("SELECT id FROM historial_medico WHERE usuario_id = :usuario_id"),
        {"usuario_id": usuario_id},
    ).scalar()
    if existente:
        return existente
    nuevo = str(uuid.uuid4())
    momento = ahora()
    conn.execute(
        text("""
            INSERT INTO historial_medico
                (id, usuario_id, tipo_sangre, alergias, notas, creado_en, actualizado_en)
            VALUES
                (:id, :usuario_id, NULL, NULL, NULL, :creado_en, :actualizado_en)
        """),
        {
            "id": nuevo,
            "usuario_id": usuario_id,
            "creado_en": momento,
            "actualizado_en": momento,
        },
    )
    return nuevo


def cuenta_existente(conn, usuario_id: str) -> None:
    existe = conn.execute(
        text("SELECT 1 FROM usuario WHERE id = :id"),
        {"id": usuario_id},
    ).scalar()
    if existe is None:
        raise ErrorAPI(404, "No existe esa cuenta")


def armar_ficha(conn, usuario_id: str) -> dict:
    """La ficha que la app vuelve a guardar en el teléfono."""
    usuario = conn.execute(
        text("""
            SELECT id, telefono, correo, nombre, apellido_paterno, apellido_materno,
                   fecha_nacimiento, activo
            FROM usuario
            WHERE id = :id
        """),
        {"id": usuario_id},
    ).mappings().first()
    if usuario is None:
        raise ErrorAPI(404, "No existe esa cuenta")

    historial = conn.execute(
        text("""
            SELECT id, tipo_sangre, alergias, notas
            FROM historial_medico
            WHERE usuario_id = :id
        """),
        {"id": usuario_id},
    ).mappings().first()

    enfermedades = conn.execute(
        text("""
            SELECT enfermedad_id
            FROM usuario_enfermedad
            WHERE usuario_id = :id
            ORDER BY creado_en, enfermedad_id
        """),
        {"id": usuario_id},
    ).scalars().all()

    antecedentes: list[str] = []
    if historial is not None:
        antecedentes = list(conn.execute(
            text("""
                SELECT descripcion
                FROM antecedente
                WHERE historial_id = :historial_id
                ORDER BY creado_en, id
            """),
            {"historial_id": historial["id"]},
        ).scalars().all())

    contactos = conn.execute(
        text("""
            SELECT id, nombre, telefono, parentesco
            FROM contacto
            WHERE usuario_id = :id
            ORDER BY creado_en, id
        """),
        {"id": usuario_id},
    ).mappings().all()

    return {
        "id": usuario["id"],
        "telefono": usuario["telefono"],
        "correo": texto_respuesta(usuario["correo"]),
        "nombre": usuario["nombre"],
        "apellido_paterno": usuario["apellido_paterno"],
        "apellido_materno": usuario["apellido_materno"],
        "fecha_nacimiento": fecha_texto(usuario["fecha_nacimiento"]),
        "activo": int(usuario["activo"]),
        "historial": {
            "id": None if historial is None else historial["id"],
            "tipo_sangre": None if historial is None else historial["tipo_sangre"],
            "alergias": "" if historial is None else texto_respuesta(historial["alergias"]),
            "notas": "" if historial is None else texto_respuesta(historial["notas"]),
            "enfermedades": list(enfermedades),
            "antecedentes": antecedentes,
        },
        "contactos": [
            {
                "id": fila["id"],
                "nombre": fila["nombre"],
                "telefono": fila["telefono"],
                "parentesco": parentesco_respuesta(fila["parentesco"]),
            }
            for fila in contactos
        ],
    }


def ficha(usuario_id: str) -> dict:
    try:
        with engine.connect() as conn:
            return armar_ficha(conn, usuario_id)
    except ErrorAPI:
        raise
    except SQLAlchemyError:
        logging.exception("No se pudo leer la ficha")
        raise ErrorAPI(503, "No se pudo completar la operación")


def enviar_sms(telefono: str, mensaje: str) -> None:
    """El código no se devuelve en el JSON. No hay proveedor de SMS: queda en el log."""
    logging.warning("SMS para %s: %s", telefono, mensaje)


@app.exception_handler(ErrorAPI)
async def responder_error(_, exc: ErrorAPI):
    return JSONResponse(status_code=exc.codigo, content={"error": exc.mensaje})


@app.exception_handler(RequestValidationError)
async def responder_validacion(_, __):
    return JSONResponse(status_code=422, content={"error": "Los datos enviados no son válidos"})


@app.post("/usuarios", response_model=UsuarioRespuesta, status_code=201)
def crear_usuario(datos: dict = Body(...)):
    """Crea cuenta, historial, enfermedades, antecedentes y contacto en una sola transacción."""
    telefono = leer_telefono(datos.get("telefono"))
    correo = leer_correo(datos.get("correo"))
    contrasena = leer_contrasena(datos.get("contrasena"))
    nombre = leer_obligatorio(datos.get("nombre"), "El nombre es obligatorio", 100, "El nombre es demasiado largo")
    apellido_paterno = leer_obligatorio(
        datos.get("apellido_paterno"),
        "El apellido paterno es obligatorio",
        100,
        "El apellido paterno es demasiado largo",
    )
    apellido_materno = leer_opcional(datos.get("apellido_materno"), 100, "El apellido materno es demasiado largo")
    fecha_nacimiento = leer_fecha(datos.get("fecha_nacimiento"))
    tipo_sangre = leer_sangre(datos.get("tipo_sangre"))
    alergias = leer_texto_libre(datos.get("alergias"), "Las alergias no son válidas")
    notas = leer_texto_libre(datos.get("notas"), "Las notas no son válidas")
    enfermedades = leer_ids_enfermedad(datos.get("enfermedades", []))
    antecedentes = leer_descripciones(datos.get("antecedentes", []))
    contacto = leer_contacto(datos.get("contacto"))
    huella = hash_contrasena(contrasena)
    usuario_id = str(uuid.uuid4())
    historial_id = str(uuid.uuid4())
    momento = ahora()

    try:
        with engine.begin() as conn:
            ocupado = conn.execute(
                text("SELECT 1 FROM usuario WHERE telefono = :telefono"),
                {"telefono": telefono},
            ).scalar()
            if ocupado:
                raise ErrorAPI(409, "Ese número ya tiene una cuenta")
            if correo:
                correo_ocupado = conn.execute(
                    text("SELECT 1 FROM usuario WHERE correo = :correo"),
                    {"correo": correo},
                ).scalar()
                if correo_ocupado:
                    raise ErrorAPI(409, "Ese correo ya tiene una cuenta")
            enfermedades_validas(conn, enfermedades)
            conn.execute(
                text("""
                    INSERT INTO usuario (
                        id, telefono, correo, contrasena_hash, nombre, apellido_paterno,
                        apellido_materno, fecha_nacimiento, activo, creado_en, actualizado_en
                    ) VALUES (
                        :id, :telefono, :correo, :contrasena_hash, :nombre, :apellido_paterno,
                        :apellido_materno, :fecha_nacimiento, 1, :creado_en, :actualizado_en
                    )
                """),
                {
                    "id": usuario_id,
                    "telefono": telefono,
                    "correo": correo,
                    "contrasena_hash": huella,
                    "nombre": nombre,
                    "apellido_paterno": apellido_paterno,
                    "apellido_materno": apellido_materno,
                    "fecha_nacimiento": fecha_nacimiento,
                    "creado_en": momento,
                    "actualizado_en": momento,
                },
            )
            conn.execute(
                text("""
                    INSERT INTO historial_medico (
                        id, usuario_id, tipo_sangre, alergias, notas, creado_en, actualizado_en
                    ) VALUES (
                        :id, :usuario_id, :tipo_sangre, :alergias, :notas, :creado_en, :actualizado_en
                    )
                """),
                {
                    "id": historial_id,
                    "usuario_id": usuario_id,
                    "tipo_sangre": tipo_sangre,
                    "alergias": alergias,
                    "notas": notas,
                    "creado_en": momento,
                    "actualizado_en": momento,
                },
            )
            insertar_enfermedades(conn, usuario_id, enfermedades)
            insertar_antecedentes(conn, historial_id, antecedentes)
            if contacto:
                conn.execute(
                    text("""
                        INSERT INTO contacto (id, usuario_id, nombre, telefono, parentesco, creado_en)
                        VALUES (:id, :usuario_id, :nombre, :telefono, :parentesco, :creado_en)
                    """),
                    {
                        "id": str(uuid.uuid4()),
                        "usuario_id": usuario_id,
                        "nombre": contacto["nombre"],
                        "telefono": contacto["telefono"],
                        "parentesco": contacto["parentesco"],
                        "creado_en": momento,
                    },
                )
    except ErrorAPI:
        raise
    except IntegrityError as exc:
        raise traducir_integridad(exc)
    except SQLAlchemyError:
        logging.exception("No se pudo crear la cuenta")
        raise ErrorAPI(503, "No se pudo completar la operación")

    return ficha(usuario_id)


@app.post("/sesion", response_model=SesionRespuesta)
def iniciar_sesion(datos: dict = Body(...)):
    """Entra solo si la cuenta existe, está activa y la contraseña coincide."""
    telefono = leer_telefono(datos.get("telefono"))
    contrasena = datos.get("contrasena")
    if not isinstance(contrasena, str):
        raise ErrorAPI(401, "El número o la contraseña no coinciden")
    try:
        with engine.connect() as conn:
            fila = conn.execute(
                text("""
                    SELECT id, contrasena_hash, activo
                    FROM usuario
                    WHERE telefono = :telefono
                """),
                {"telefono": telefono},
            ).mappings().first()
    except SQLAlchemyError:
        logging.exception("No se pudo iniciar sesión")
        raise ErrorAPI(503, "No se pudo completar la operación")

    huella = fila["contrasena_hash"] if fila else HUELLA_DE_RELLENO
    coincide = contrasena_coincide(contrasena, huella)
    if fila is None or not coincide or not int(fila["activo"]):
        raise ErrorAPI(401, "El número o la contraseña no coinciden")
    return {"token": crear_token(fila["id"]), "usuario": ficha(fila["id"])}


@app.post("/usuarios/recuperar", status_code=204)
def recuperar_contrasena(datos: dict = Body(...)):
    """Invalida códigos viejos, crea uno de 6 dígitos por 10 minutos y lo manda por SMS."""
    telefono = leer_telefono(datos.get("telefono"))
    try:
        with engine.begin() as conn:
            usuario_id = conn.execute(
                text("SELECT id FROM usuario WHERE telefono = :telefono AND activo = 1"),
                {"telefono": telefono},
            ).scalar()
            if usuario_id is None:
                raise ErrorAPI(404, "Ese número no tiene cuenta")
            conn.execute(
                text("""
                    UPDATE codigo_recuperacion
                    SET usado = 1
                    WHERE usuario_id = :usuario_id AND usado = 0
                """),
                {"usuario_id": usuario_id},
            )
            codigo = f"{secrets.randbelow(1_000_000):06d}"
            conn.execute(
                text("""
                    INSERT INTO codigo_recuperacion (id, usuario_id, codigo, vence_en, usado)
                    VALUES (:id, :usuario_id, :codigo, :vence_en, 0)
                """),
                {
                    "id": str(uuid.uuid4()),
                    "usuario_id": usuario_id,
                    "codigo": codigo,
                    "vence_en": ahora() + timedelta(minutes=10),
                },
            )
    except ErrorAPI:
        raise
    except SQLAlchemyError:
        logging.exception("No se pudo crear el código")
        raise ErrorAPI(503, "No se pudo completar la operación")

    enviar_sms(telefono, f"Tu código de Vitalia es {codigo}. Vence en 10 minutos.")
    return Response(status_code=204)


@app.post("/usuarios/restablecer", status_code=204)
def restablecer_contrasena(datos: dict = Body(...)):
    """Cambia la contraseña si el código existe, no se usó y no venció."""
    telefono = leer_telefono(datos.get("telefono"))
    codigo = datos.get("codigo")
    if not isinstance(codigo, str) or len(codigo) != 6 or not codigo.isdigit():
        raise ErrorAPI(422, "El código no es correcto o ya venció")
    contrasena = leer_contrasena(datos.get("contrasena_nueva"))
    huella = hash_contrasena(contrasena)
    try:
        with engine.begin() as conn:
            fila = conn.execute(
                text("""
                    SELECT c.id
                    FROM codigo_recuperacion c
                    JOIN usuario u ON u.id = c.usuario_id
                    WHERE u.telefono = :telefono
                      AND c.codigo = :codigo
                      AND c.usado = 0
                      AND c.vence_en > :ahora
                """),
                {"telefono": telefono, "codigo": codigo, "ahora": ahora()},
            ).mappings().first()
            if fila is None:
                raise ErrorAPI(422, "El código no es correcto o ya venció")
            conn.execute(
                text("UPDATE codigo_recuperacion SET usado = 1 WHERE id = :id"),
                {"id": fila["id"]},
            )
            conn.execute(
                text("""
                    UPDATE usuario
                    SET contrasena_hash = :huella, actualizado_en = :actualizado_en
                    WHERE telefono = :telefono
                """),
                {"huella": huella, "actualizado_en": ahora(), "telefono": telefono},
            )
    except ErrorAPI:
        raise
    except SQLAlchemyError:
        logging.exception("No se pudo restablecer la contraseña")
        raise ErrorAPI(503, "No se pudo completar la operación")
    return Response(status_code=204)


@app.get("/usuarios/{usuario_id}", response_model=UsuarioRespuesta)
def obtener_usuario(usuario_id: str, token_id: str = Depends(usuario_actual)):
    exigir_propio(token_id, usuario_id)
    return ficha(usuario_id)


@app.patch("/usuarios/{usuario_id}", response_model=UsuarioRespuesta)
def actualizar_usuario(usuario_id: str, datos: dict = Body(...), token_id: str = Depends(usuario_actual)):
    """Actualiza solo los campos que vienen. activo = 0 da de baja sin borrar filas."""
    exigir_propio(token_id, usuario_id)
    cambios: dict = {"id": usuario_id, "actualizado_en": ahora()}
    columnas: list[str] = []

    if "nombre" in datos:
        cambios["nombre"] = leer_obligatorio(
            datos.get("nombre"), "El nombre es obligatorio", 100, "El nombre es demasiado largo"
        )
        columnas.append("nombre = :nombre")
    if "apellido_paterno" in datos:
        cambios["apellido_paterno"] = leer_obligatorio(
            datos.get("apellido_paterno"),
            "El apellido paterno es obligatorio",
            100,
            "El apellido paterno es demasiado largo",
        )
        columnas.append("apellido_paterno = :apellido_paterno")
    if "apellido_materno" in datos:
        cambios["apellido_materno"] = leer_opcional(
            datos.get("apellido_materno"), 100, "El apellido materno es demasiado largo"
        )
        columnas.append("apellido_materno = :apellido_materno")
    if "telefono" in datos:
        cambios["telefono"] = leer_telefono(datos.get("telefono"))
        columnas.append("telefono = :telefono")
    if "correo" in datos:
        cambios["correo"] = leer_correo(datos.get("correo"))
        columnas.append("correo = :correo")
    if "fecha_nacimiento" in datos:
        cambios["fecha_nacimiento"] = leer_fecha(datos.get("fecha_nacimiento"))
        columnas.append("fecha_nacimiento = :fecha_nacimiento")
    if "activo" in datos:
        valor = datos.get("activo")
        if isinstance(valor, bool) or valor not in (0, 1):
            raise ErrorAPI(422, "El estado de la cuenta no es válido")
        cambios["activo"] = int(valor)
        columnas.append("activo = :activo")

    try:
        with engine.begin() as conn:
            cuenta_existente(conn, usuario_id)
            if "telefono" in cambios:
                otro = conn.execute(
                    text("SELECT 1 FROM usuario WHERE telefono = :telefono AND id <> :id"),
                    {"telefono": cambios["telefono"], "id": usuario_id},
                ).scalar()
                if otro:
                    raise ErrorAPI(409, "Ese número ya tiene una cuenta")
            if "correo" in cambios and cambios["correo"]:
                otro = conn.execute(
                    text("SELECT 1 FROM usuario WHERE correo = :correo AND id <> :id"),
                    {"correo": cambios["correo"], "id": usuario_id},
                ).scalar()
                if otro:
                    raise ErrorAPI(409, "Ese correo ya tiene una cuenta")
            if columnas:
                columnas.append("actualizado_en = :actualizado_en")
                conn.execute(
                    text(f"UPDATE usuario SET {', '.join(columnas)} WHERE id = :id"),
                    cambios,
                )
    except ErrorAPI:
        raise
    except IntegrityError as exc:
        raise traducir_integridad(exc)
    except SQLAlchemyError:
        logging.exception("No se pudo actualizar la cuenta")
        raise ErrorAPI(503, "No se pudo completar la operación")
    return ficha(usuario_id)


@app.patch("/usuarios/{usuario_id}/historial", response_model=UsuarioRespuesta)
def actualizar_historial(usuario_id: str, datos: dict = Body(...), token_id: str = Depends(usuario_actual)):
    exigir_propio(token_id, usuario_id)
    cambios: dict = {"actualizado_en": ahora()}
    columnas: list[str] = []
    if "tipo_sangre" in datos:
        cambios["tipo_sangre"] = leer_sangre(datos.get("tipo_sangre"))
        columnas.append("tipo_sangre = :tipo_sangre")
    if "alergias" in datos:
        cambios["alergias"] = leer_texto_libre(datos.get("alergias"), "Las alergias no son válidas")
        columnas.append("alergias = :alergias")
    if "notas" in datos:
        cambios["notas"] = leer_texto_libre(datos.get("notas"), "Las notas no son válidas")
        columnas.append("notas = :notas")

    try:
        with engine.begin() as conn:
            cuenta_existente(conn, usuario_id)
            historial_id = asegurar_historial(conn, usuario_id)
            if columnas:
                cambios["id"] = historial_id
                columnas.append("actualizado_en = :actualizado_en")
                conn.execute(
                    text(f"UPDATE historial_medico SET {', '.join(columnas)} WHERE id = :id"),
                    cambios,
                )
    except ErrorAPI:
        raise
    except SQLAlchemyError:
        logging.exception("No se pudo actualizar el historial")
        raise ErrorAPI(503, "No se pudo completar la operación")
    return ficha(usuario_id)


@app.put("/usuarios/{usuario_id}/enfermedades", response_model=UsuarioRespuesta)
def reemplazar_enfermedades(usuario_id: str, datos: dict = Body(...), token_id: str = Depends(usuario_actual)):
    """Borra las enfermedades de la cuenta e inserta el conjunto nuevo."""
    exigir_propio(token_id, usuario_id)
    if "enfermedades" not in datos:
        raise ErrorAPI(422, "Las enfermedades deben ser una lista")
    ids = leer_ids_enfermedad(datos.get("enfermedades"))
    try:
        with engine.begin() as conn:
            cuenta_existente(conn, usuario_id)
            enfermedades_validas(conn, ids)
            conn.execute(
                text("DELETE FROM usuario_enfermedad WHERE usuario_id = :usuario_id"),
                {"usuario_id": usuario_id},
            )
            insertar_enfermedades(conn, usuario_id, ids)
    except ErrorAPI:
        raise
    except SQLAlchemyError:
        logging.exception("No se pudieron guardar las enfermedades")
        raise ErrorAPI(503, "No se pudo completar la operación")
    return ficha(usuario_id)


@app.put("/historiales/{historial_id}/antecedentes", response_model=UsuarioRespuesta)
def reemplazar_antecedentes(historial_id: str, datos: dict = Body(...), token_id: str = Depends(usuario_actual)):
    """Sustituye los textos del historial. El historial tiene que ser del token."""
    if "descripciones" not in datos:
        raise ErrorAPI(422, "Los antecedentes deben ser una lista")
    descripciones = leer_descripciones(datos.get("descripciones"))
    try:
        with engine.begin() as conn:
            historial = conn.execute(
                text("SELECT id, usuario_id FROM historial_medico WHERE id = :id"),
                {"id": historial_id},
            ).mappings().first()
            if historial is None:
                raise ErrorAPI(404, "No existe ese historial")
            if historial["usuario_id"] != token_id:
                raise ErrorAPI(403, "No tienes acceso a esta cuenta")
            conn.execute(
                text("DELETE FROM antecedente WHERE historial_id = :historial_id"),
                {"historial_id": historial_id},
            )
            insertar_antecedentes(conn, historial_id, descripciones)
            dueno = historial["usuario_id"]
    except ErrorAPI:
        raise
    except SQLAlchemyError:
        logging.exception("No se pudieron guardar los antecedentes")
        raise ErrorAPI(503, "No se pudo completar la operación")
    return ficha(dueno)


@app.get("/usuarios/{usuario_id}/contactos", response_model=list[ContactoRespuesta])
def listar_contactos(usuario_id: str, token_id: str = Depends(usuario_actual)):
    exigir_propio(token_id, usuario_id)
    return ficha(usuario_id)["contactos"]


@app.post("/usuarios/{usuario_id}/contactos", response_model=ContactoRespuesta, status_code=201)
def crear_contacto(usuario_id: str, datos: dict = Body(...), token_id: str = Depends(usuario_actual)):
    exigir_propio(token_id, usuario_id)
    contacto = leer_contacto(datos)
    if contacto is None:
        raise ErrorAPI(422, "El contacto no es válido")
    contacto_id = str(uuid.uuid4())
    try:
        with engine.begin() as conn:
            cuenta_existente(conn, usuario_id)
            conn.execute(
                text("""
                    INSERT INTO contacto (id, usuario_id, nombre, telefono, parentesco, creado_en)
                    VALUES (:id, :usuario_id, :nombre, :telefono, :parentesco, :creado_en)
                """),
                {
                    "id": contacto_id,
                    "usuario_id": usuario_id,
                    "nombre": contacto["nombre"],
                    "telefono": contacto["telefono"],
                    "parentesco": contacto["parentesco"],
                    "creado_en": ahora(),
                },
            )
    except ErrorAPI:
        raise
    except SQLAlchemyError:
        logging.exception("No se pudo guardar el contacto")
        raise ErrorAPI(503, "No se pudo completar la operación")
    return {"id": contacto_id, **contacto}


def contacto_del_dueno(conn, contacto_id: str, token_id: str):
    fila = conn.execute(
        text("SELECT id, usuario_id, nombre, telefono, parentesco FROM contacto WHERE id = :id"),
        {"id": contacto_id},
    ).mappings().first()
    if fila is None:
        raise ErrorAPI(404, "No existe ese contacto")
    if fila["usuario_id"] != token_id:
        raise ErrorAPI(403, "No tienes acceso a esta cuenta")
    return fila


@app.patch("/contactos/{contacto_id}", response_model=ContactoRespuesta)
def actualizar_contacto(contacto_id: str, datos: dict = Body(...), token_id: str = Depends(usuario_actual)):
    """Cambia nombre, teléfono o parentesco solo si el contacto es de esta cuenta."""
    cambios = {}
    if "nombre" in datos:
        cambios["nombre"] = leer_obligatorio(
            datos.get("nombre"),
            "El nombre del contacto es obligatorio",
            150,
            "El nombre del contacto es demasiado largo",
        )
    if "telefono" in datos:
        cambios["telefono"] = leer_telefono(datos.get("telefono"))
    if "parentesco" in datos:
        contacto = leer_contacto({
            "nombre": "valido",
            "telefono": "0000000000",
            "parentesco": datos.get("parentesco"),
        })
        cambios["parentesco"] = contacto["parentesco"]

    try:
        with engine.begin() as conn:
            fila = contacto_del_dueno(conn, contacto_id, token_id)
            if cambios:
                asignaciones = ", ".join(f"{campo} = :{campo}" for campo in cambios)
                conn.execute(
                    text(f"UPDATE contacto SET {asignaciones} WHERE id = :id"),
                    {"id": contacto_id, **cambios},
                )
            else:
                cambios = {
                    "nombre": fila["nombre"],
                    "telefono": fila["telefono"],
                    "parentesco": parentesco_respuesta(fila["parentesco"]),
                }
    except ErrorAPI:
        raise
    except SQLAlchemyError:
        logging.exception("No se pudo actualizar el contacto")
        raise ErrorAPI(503, "No se pudo completar la operación")
    return {
        "id": contacto_id,
        "nombre": cambios.get("nombre", fila["nombre"]),
        "telefono": cambios.get("telefono", fila["telefono"]),
        "parentesco": cambios.get("parentesco", parentesco_respuesta(fila["parentesco"])),
    }


@app.delete("/contactos/{contacto_id}", status_code=204)
def borrar_contacto(contacto_id: str, token_id: str = Depends(usuario_actual)):
    try:
        with engine.begin() as conn:
            contacto_del_dueno(conn, contacto_id, token_id)
            conn.execute(text("DELETE FROM contacto WHERE id = :id"), {"id": contacto_id})
    except ErrorAPI:
        raise
    except SQLAlchemyError:
        logging.exception("No se pudo borrar el contacto")
        raise ErrorAPI(503, "No se pudo completar la operación")
    return Response(status_code=204)


# Une medicina, cita y enfermedades. Varias enfermedades salen en varias filas.
QUERY_MEDICINAS = text("""
    SELECT
        m.id,
        m.nombre,
        m.dosis,
        m.indicaciones,
        m.creado_en,
        c.id AS cita_id,
        c.nombre_doctor,
        c.fecha_hora AS fecha_receta,
        e.titulo AS enfermedad
    FROM medicina m
    JOIN historial_medico h ON h.id = m.historial_id
    LEFT JOIN cita c ON c.id = m.cita_id
    LEFT JOIN enfermedad_medicina em ON em.medicina_id = m.id
    LEFT JOIN enfermedad e ON e.id = em.enfermedad_id
    WHERE h.usuario_id = :usuario_id AND m.activa = 1
    ORDER BY m.nombre, e.titulo
""")


def leer_medicina_nueva(datos: dict) -> dict:
    """Nombre obligatorio. El id es opcional para que el celular y la base usen el mismo."""
    medicina_id = datos.get("id")
    if medicina_id in (None, ""):
        medicina_id = str(uuid.uuid4())
    elif not isinstance(medicina_id, str):
        raise ErrorAPI(422, "El id de la medicina no es válido")
    else:
        try:
            medicina_id = str(uuid.UUID(medicina_id))
        except ValueError:
            raise ErrorAPI(422, "El id de la medicina no es válido")

    nombre = datos.get("nombre")
    if not isinstance(nombre, str) or not nombre.strip() or len(nombre.strip()) > 150:
        raise ErrorAPI(422, "El nombre de la medicina es obligatorio")
    dosis = datos.get("dosis")
    if dosis is not None:
        if not isinstance(dosis, str) or len(dosis.strip()) > 100:
            raise ErrorAPI(422, "La dosis no es válida")
        dosis = dosis.strip() or None
    indicaciones = datos.get("indicaciones")
    if indicaciones is not None:
        if not isinstance(indicaciones, str):
            raise ErrorAPI(422, "Las indicaciones no son válidas")
        indicaciones = indicaciones.strip() or None
    return {
        "id": medicina_id,
        "nombre": nombre.strip(),
        "dosis": dosis,
        "indicaciones": indicaciones,
    }


@app.get("/usuarios/{usuario_id}/medicinas", response_model=list[MedicinaRespuesta])
def listar_medicinas(usuario_id: str, token_id: str = Depends(usuario_actual)):
    """Lista las medicinas del usuario. Varias filas de la misma medicina se juntan en una."""
    exigir_propio(token_id, usuario_id)
    try:
        with engine.connect() as conn:
            cuenta_existente(conn, usuario_id)
            filas = conn.execute(QUERY_MEDICINAS, {"usuario_id": usuario_id}).mappings().all()
    except ErrorAPI:
        raise
    except SQLAlchemyError:
        logging.exception("No se pudieron leer las medicinas")
        raise ErrorAPI(503, "No se pudo consultar la base de datos")

    return agrupar_medicinas(filas)


def agrupar_medicinas(filas) -> list[dict]:
    """Junta en una sola medicina las filas que trae QUERY_MEDICINAS por cada enfermedad."""
    medicinas: dict[str, dict] = {}
    for fila in filas:
        medicina = medicinas.get(fila["id"])
        if medicina is None:
            receta = None
            if fila["cita_id"]:
                receta = {
                    "cita_id": fila["cita_id"],
                    "doctor": fila["nombre_doctor"],
                    "fecha": fila["fecha_receta"],
                }
            medicina = {
                "id": fila["id"],
                "nombre": fila["nombre"],
                "dosis": fila["dosis"],
                "indicaciones": fila["indicaciones"],
                "enfermedades": [],
                "receta": receta,
                "creado_en": fila["creado_en"],
            }
            medicinas[fila["id"]] = medicina
        if fila["enfermedad"]:
            medicina["enfermedades"].append(fila["enfermedad"])
    return list(medicinas.values())


@app.post("/usuarios/{usuario_id}/medicinas", response_model=MedicinaRespuesta, status_code=201)
def registrar_medicina(usuario_id: str, datos: dict = Body(...), token_id: str = Depends(usuario_actual)):
    """Registra una medicina anotada por el usuario. Todavía no trae receta ni enfermedades."""
    exigir_propio(token_id, usuario_id)
    nueva = leer_medicina_nueva(datos)
    try:
        with engine.begin() as conn:
            cuenta_existente(conn, usuario_id)
            historial_id = asegurar_historial(conn, usuario_id)
            ya_existe = conn.execute(
                text("SELECT 1 FROM medicina WHERE id = :id"),
                {"id": nueva["id"]},
            ).scalar()
            if ya_existe:
                raise ErrorAPI(409, "Esa medicina ya está registrada")
            conn.execute(
                text("""
                    INSERT INTO medicina (id, historial_id, nombre, dosis, indicaciones)
                    VALUES (:id, :historial_id, :nombre, :dosis, :indicaciones)
                """),
                {
                    "id": nueva["id"],
                    "historial_id": historial_id,
                    "nombre": nueva["nombre"],
                    "dosis": nueva["dosis"],
                    "indicaciones": nueva["indicaciones"],
                },
            )
            fila = conn.execute(
                text("""
                    SELECT id, nombre, dosis, indicaciones, creado_en
                    FROM medicina
                    WHERE id = :id
                """),
                {"id": nueva["id"]},
            ).mappings().one()
    except ErrorAPI:
        raise
    except SQLAlchemyError:
        logging.exception("No se pudo guardar la medicina")
        raise ErrorAPI(503, "No se pudo guardar la medicina")

    return {
        "id": fila["id"],
        "nombre": fila["nombre"],
        "dosis": fila["dosis"],
        "indicaciones": fila["indicaciones"],
        "enfermedades": [],
        "receta": None,
        "creado_en": fila["creado_en"],
    }


@app.put("/usuarios/{usuario_id}/medicinas/{medicina_id}", response_model=MedicinaRespuesta)
def editar_medicina(usuario_id: str, medicina_id: str, datos: dict = Body(...), token_id: str = Depends(usuario_actual)):
    """Cambia nombre, dosis e indicaciones de una medicina activa. El horario no se manda: vive en el celular.
    La receta y las enfermedades se conservan."""
    exigir_propio(token_id, usuario_id)
    # Mismas reglas que al registrar. El id de la ruta manda sobre el del cuerpo.
    cambios = leer_medicina_nueva({**datos, "id": medicina_id})
    try:
        with engine.begin() as conn:
            cuenta_existente(conn, usuario_id)
            existe = conn.execute(
                text("""
                    SELECT 1 FROM medicina m
                    JOIN historial_medico h ON h.id = m.historial_id
                    WHERE m.id = :id AND h.usuario_id = :usuario_id AND m.activa = 1
                """),
                {"id": cambios["id"], "usuario_id": usuario_id},
            ).scalar()
            if existe is None:
                raise ErrorAPI(404, "No existe esa medicina")
            conn.execute(
                text("""
                    UPDATE medicina
                    SET nombre = :nombre, dosis = :dosis, indicaciones = :indicaciones, actualizado_en = :momento
                    WHERE id = :id
                """),
                {**cambios, "momento": ahora()},
            )
            filas = conn.execute(QUERY_MEDICINAS, {"usuario_id": usuario_id}).mappings().all()
    except ErrorAPI:
        raise
    except SQLAlchemyError:
        logging.exception("No se pudo editar la medicina")
        raise ErrorAPI(503, "No se pudo editar la medicina")
    return next(m for m in agrupar_medicinas(filas) if m["id"] == cambios["id"])


@app.delete("/usuarios/{usuario_id}/medicinas/{medicina_id}", status_code=204)
def borrar_medicina(usuario_id: str, medicina_id: str, token_id: str = Depends(usuario_actual)):
    """Borrado lógico: la medicina queda con activa = 0 y deja de salir en la lista.
    Borrar otra vez la misma no falla, para que el celular pueda reintentar sin errores."""
    exigir_propio(token_id, usuario_id)
    try:
        medicina_id = str(uuid.UUID(medicina_id))
    except ValueError:
        raise ErrorAPI(422, "El id de la medicina no es válido")
    try:
        with engine.begin() as conn:
            cuenta_existente(conn, usuario_id)
            # Solo una medicina del historial de esta cuenta.
            existe = conn.execute(
                text("""
                    SELECT 1 FROM medicina m
                    JOIN historial_medico h ON h.id = m.historial_id
                    WHERE m.id = :id AND h.usuario_id = :usuario_id
                """),
                {"id": medicina_id, "usuario_id": usuario_id},
            ).scalar()
            if existe is None:
                raise ErrorAPI(404, "No existe esa medicina")
            conn.execute(
                text("UPDATE medicina SET activa = 0, actualizado_en = :momento WHERE id = :id"),
                {"id": medicina_id, "momento": ahora()},
            )
    except ErrorAPI:
        raise
    except SQLAlchemyError:
        logging.exception("No se pudo borrar la medicina")
        raise ErrorAPI(503, "No se pudo borrar la medicina")
    return Response(status_code=204)


def leer_coordenada(valor, limite: int, mensaje: str) -> float:
    """Número entre -limite y limite. Un booleano no cuenta como número."""
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        raise ErrorAPI(422, mensaje)
    if not -limite <= valor <= limite:
        raise ErrorAPI(422, mensaje)
    return round(float(valor), 6)


def leer_telefono_llamado(valor) -> str:
    """Solo dígitos, de 1 a 15. Acepta números cortos como 911."""
    if not isinstance(valor, str) or not valor.strip().isdigit() or len(valor.strip()) > 15:
        raise ErrorAPI(422, "El número llamado no es válido")
    return valor.strip()


def datos_para_emergencia(conn, usuario_id: str) -> dict:
    """Copia de la ficha al momento del botón. No cambia si luego se edita el perfil."""
    perfil = armar_ficha(conn, usuario_id)
    nombre = " ".join(
        parte
        for parte in (perfil["nombre"], perfil["apellido_paterno"], perfil["apellido_materno"])
        if parte
    )
    contactos = perfil["contactos"]
    historial = perfil["historial"]
    # Los nombres de las enfermedades, no sus ids, para que el panel no tenga que buscar el catálogo
    enfermedades = conn.execute(
        text("""
            SELECT e.titulo
            FROM usuario_enfermedad ue
            JOIN enfermedad e ON e.id = ue.enfermedad_id
            WHERE ue.usuario_id = :id
            ORDER BY ue.creado_en, ue.enfermedad_id
        """),
        {"id": usuario_id},
    ).scalars().all()
    medicinas = conn.execute(
        text("""
            SELECT m.nombre, m.dosis
            FROM medicina m
            JOIN historial_medico h ON h.id = m.historial_id
            WHERE h.usuario_id = :id AND m.activa = 1
            ORDER BY m.nombre
        """),
        {"id": usuario_id},
    ).mappings().all()
    return {
        "nombre": nombre,
        # El de la cuenta, para que Cruz Roja pueda llamarle a la persona
        "telefono": perfil["telefono"],
        "alergias": historial["alergias"],
        "tipo_sangre": historial["tipo_sangre"],
        "contacto": contactos[0]["telefono"] if contactos else None,
        # Lo que el panel despliega en "Ver historial médico"
        "fecha_nacimiento": perfil["fecha_nacimiento"],
        "enfermedades": list(enfermedades),
        "antecedentes": historial["antecedentes"],
        "notas": historial["notas"],
        "medicinas": [{"nombre": fila["nombre"], "dosis": fila["dosis"]} for fila in medicinas],
        "contactos": [
            {"nombre": c["nombre"], "telefono": c["telefono"], "parentesco": c["parentesco"]}
            for c in contactos
        ],
    }


@app.post("/usuarios/{usuario_id}/emergencias", response_model=EmergenciaRespuesta, status_code=201)
def registrar_emergencia(usuario_id: str, datos: dict = Body(...), token_id: str = Depends(usuario_actual)):
    """El reloj o el celular solo manda ubicación y número. Lo médico sale de la cuenta del token."""
    exigir_propio(token_id, usuario_id)
    return guardar_emergencia(usuario_id, datos)


@app.post("/emergencias", response_model=EmergenciaRespuesta, status_code=201)
def registrar_emergencia_sin_cuenta(datos: dict = Body(...)):
    """Sin token. El reloj la usa cuando no está ligado al celular, así el aviso sale aunque no haya cuenta."""
    return guardar_emergencia(None, datos)


# Lo que puede venir en "origen" del body de una emergencia.
ORIGENES = {"telefono", "reloj"}


def nombre_sin_cuenta(valor) -> str:
    """Nombre que manda la app en una emergencia sin cuenta. Si no es texto queda vacío, nunca se rechaza la emergencia."""
    if not isinstance(valor, str):
        return ""
    return " ".join(valor.split())[:150]


def telefono_sin_cuenta(valor) -> str | None:
    """Teléfono de la persona en una emergencia sin cuenta. Solo dígitos, de 7 a 15. Si no sirve queda null."""
    if not isinstance(valor, str):
        return None
    digitos = "".join(c for c in valor if c.isdigit())
    return digitos if 7 <= len(digitos) <= 15 else None


def guardar_emergencia(usuario_id: str | None, datos: dict) -> dict:
    """Sin cuenta no hay ficha que copiar, así que datos_enviados va vacío."""
    latitud = leer_coordenada(datos.get("latitud"), 90, "La latitud no es válida")
    longitud = leer_coordenada(datos.get("longitud"), 180, "La longitud no es válida")
    telefono_llamado = leer_telefono_llamado(datos.get("telefono_llamado"))
    # Opcional. Cualquier otro valor se guarda como NULL en vez de rechazar la emergencia.
    origen = datos.get("origen") if datos.get("origen") in ORIGENES else None
    emergencia_id = str(uuid.uuid4())
    creado_en = ahora().replace(microsecond=0)
    try:
        with engine.begin() as conn:
            if usuario_id:
                enviados = datos_para_emergencia(conn, usuario_id)
            else:
                # Sin cuenta no hay ficha, solo el nombre y el teléfono que mandó la app si los tenía
                enviados = {
                    "nombre": nombre_sin_cuenta(datos.get("nombre")),
                    "telefono": telefono_sin_cuenta(datos.get("telefono")),
                    "alergias": "",
                    "tipo_sangre": None,
                    "contacto": None,
                }
            conn.execute(
                text("""
                    INSERT INTO emergencia
                        (id, usuario_id, latitud, longitud, telefono_llamado, origen, datos_enviados, creado_en)
                    VALUES
                        (:id, :usuario_id, :latitud, :longitud, :telefono_llamado, :origen, :datos_enviados, :creado_en)
                """),
                {
                    "id": emergencia_id,
                    "usuario_id": usuario_id,
                    "latitud": latitud,
                    "longitud": longitud,
                    "telefono_llamado": telefono_llamado,
                    "origen": origen,
                    "datos_enviados": json.dumps(enviados, ensure_ascii=False),
                    "creado_en": creado_en,
                },
            )
    except ErrorAPI:
        raise
    except SQLAlchemyError:
        logging.exception("No se pudo guardar la emergencia")
        raise ErrorAPI(503, "No se pudo guardar la emergencia")

    return {
        "id": emergencia_id,
        "usuario_id": usuario_id,
        "latitud": latitud,
        "longitud": longitud,
        "telefono_llamado": telefono_llamado,
        "origen": origen,
        "datos_enviados": enviados,
        "creado_en": creado_en,
    }


def clave_cruz_roja(authorization: str | None = Header(default=None)) -> None:
    """Lee Authorization: Bearer <clave> del panel. No es un token de usuario."""
    partes = (authorization or "").split(" ", 1)
    if len(partes) != 2 or partes[0].lower() != "bearer" or not partes[1].strip():
        raise ErrorAPI(401, "Falta la clave")
    if not CRUZ_ROJA_CLAVE or not secrets.compare_digest(
        partes[1].strip().encode(), CRUZ_ROJA_CLAVE.encode()
    ):
        raise ErrorAPI(401, "La clave no es válida")


@app.get("/emergencias", response_model=list[EmergenciaRespuesta], dependencies=[Depends(clave_cruz_roja)])
def listar_emergencias():
    """Todas las emergencias, la más nueva primero. Solo para el panel de Cruz Roja."""
    try:
        filas = leer_emergencias(COLUMNAS_EMERGENCIA)
    except SQLAlchemyError:
        # Si a la base le faltan las columnas nuevas (descripción, estado o la tabla de mensajes), el panel
        # sigue funcionando con las de antes, solo sin "Qué pasó", sin estado y sin mensajes nuevos
        try:
            filas = leer_emergencias(COLUMNAS_EMERGENCIA_BASE)
            logging.exception("Faltan columnas en emergencia o la tabla mensaje_emergencia. Se leen las básicas")
        except SQLAlchemyError:
            logging.exception("No se pudieron leer las emergencias")
            raise ErrorAPI(503, "No se pudo consultar la base de datos")

    return [emergencia_desde_fila(fila) for fila in filas]


def leer_emergencias(columnas: str):
    with engine.connect() as conn:
        return conn.execute(text(f"""
            SELECT {columnas}
            FROM emergencia
            ORDER BY creado_en DESC, id
        """)).mappings().all()


COLUMNAS_EMERGENCIA_BASE = "id, usuario_id, latitud, longitud, telefono_llamado, origen, datos_enviados, creado_en"


# mensajes_sin_leer cuenta lo que escribió la persona y nadie del panel ha abierto todavía
COLUMNAS_EMERGENCIA = """id, usuario_id, latitud, longitud, telefono_llamado, origen, datos_enviados, creado_en,
                descripcion, transcripcion, descrita_en, estado, cerrada_en, resuelta,
                (SELECT COUNT(*) FROM mensaje_emergencia m
                 WHERE m.emergencia_id = emergencia.id AND m.remitente_tipo = 'usuario'
                   AND m.leido_en IS NULL AND m.tipo IN ('texto', 'audio')) AS mensajes_sin_leer"""

ESTADOS_EMERGENCIA = {"abierta", "asignada", "en_camino", "atendida", "cerrada"}


@app.patch(
    "/emergencias/{emergencia_id}",
    response_model=EmergenciaRespuesta,
    dependencies=[Depends(clave_cruz_roja)],
)
def cambiar_estado_emergencia(emergencia_id: str, datos: dict = Body(...)):
    """Cruz Roja cierra o vuelve a abrir una emergencia desde el panel, o la marca como resuelta.
    Body: { "estado" }, { "resuelta" } o los dos.
    Al cerrarla se guarda cerrada_en y se marca resuelta, salvo indicacion explicita del panel.
    Al reabrirla vuelve a quedar pendiente. El panel ya no tiene boton de cerrar: marcarla resuelta
    (sin mandar estado) tambien la cierra, asi la app de la persona termina el chat y quita la burbuja.
    Regresarla a la lista solo le quita lo resuelta; el chat no se vuelve a abrir."""
    cambios = []
    valores = {"ahora": ahora().replace(microsecond=0), "id": emergencia_id}
    if "estado" not in datos and datos.get("resuelta") is True:
        datos = {**datos, "estado": "cerrada"}
    if "estado" in datos:
        if datos["estado"] not in ESTADOS_EMERGENCIA:
            raise ErrorAPI(422, "El estado no es válido")
        cambios.append("estado = :estado")
        cambios.append("cerrada_en = CASE WHEN :estado = 'cerrada' THEN COALESCE(cerrada_en, :ahora) ELSE NULL END")
        valores["estado"] = datos["estado"]
    if "resuelta" in datos or "estado" in datos:
        resuelta = datos["resuelta"] if "resuelta" in datos else datos["estado"] == "cerrada"
        if not isinstance(resuelta, bool):
            raise ErrorAPI(422, "resuelta debe ser true o false")
        cambios.append("resuelta = :resuelta")
        valores["resuelta"] = resuelta
    if not cambios:
        raise ErrorAPI(422, "Manda estado o resuelta")
    try:
        with engine.begin() as conn:
            cambiadas = conn.execute(
                text(f"UPDATE emergencia SET {', '.join(cambios)} WHERE id = :id"),
                valores,
            ).rowcount
            if cambiadas == 0:
                raise ErrorAPI(404, "No se encontró la emergencia")
            fila = conn.execute(
                text(f"SELECT {COLUMNAS_EMERGENCIA} FROM emergencia WHERE id = :id"),
                {"id": emergencia_id},
            ).mappings().one()
    except ErrorAPI:
        raise
    except SQLAlchemyError:
        logging.exception("No se pudo cambiar el estado de la emergencia")
        raise ErrorAPI(503, "No se pudo cambiar el estado")
    return emergencia_desde_fila(fila)


def emergencia_desde_fila(fila) -> dict:
    """MySQL regresa la columna JSON como texto."""
    enviados = fila["datos_enviados"]
    if isinstance(enviados, str):
        enviados = json.loads(enviados)
    return dict(fila, datos_enviados=enviados)


def leer_texto_emergencia(valor, maximo: int, obligatorio: bool, mensaje: str) -> str | None:
    """Texto de la persona. Junta espacios de más. Vacío es null si no es obligatorio."""
    if valor is None and not obligatorio:
        return None
    if not isinstance(valor, str):
        raise ErrorAPI(422, mensaje)
    limpio = " ".join(valor.split())
    if not limpio:
        if obligatorio:
            raise ErrorAPI(422, mensaje)
        return None
    if len(limpio) > maximo:
        raise ErrorAPI(422, mensaje)
    return limpio


@app.patch("/usuarios/{usuario_id}/emergencias/{emergencia_id}", response_model=EmergenciaRespuesta)
def describir_emergencia(
    usuario_id: str, emergencia_id: str, datos: dict = Body(...), token_id: str = Depends(usuario_actual)
):
    """Después de pedir ayuda, la persona cuenta qué pasó con su voz. El celular lo pasa a texto,
    lo resume y la persona lo confirma. Aquí se guarda para que Cruz Roja lo vea en el panel.
    Solo la cuenta que pidió la ayuda puede describirla, y se puede volver a describir."""
    exigir_propio(token_id, usuario_id)
    descripcion = leer_texto_emergencia(datos.get("descripcion"), 500, True, "La descripción no es válida")
    transcripcion = leer_texto_emergencia(datos.get("transcripcion"), 2000, False, "La transcripción no es válida")
    try:
        with engine.begin() as conn:
            cambiadas = conn.execute(
                text("""
                    UPDATE emergencia
                    SET descripcion = :descripcion, transcripcion = :transcripcion, descrita_en = :descrita_en
                    WHERE id = :id AND usuario_id = :usuario_id
                """),
                {
                    "descripcion": descripcion,
                    "transcripcion": transcripcion,
                    "descrita_en": ahora().replace(microsecond=0),
                    "id": emergencia_id,
                    "usuario_id": usuario_id,
                },
            ).rowcount
            if cambiadas == 0:
                raise ErrorAPI(404, "No se encontró la emergencia")
            fila = conn.execute(
                text(f"SELECT {COLUMNAS_EMERGENCIA} FROM emergencia WHERE id = :id"),
                {"id": emergencia_id},
            ).mappings().one()
    except ErrorAPI:
        raise
    except SQLAlchemyError:
        logging.exception("No se pudo describir la emergencia")
        raise ErrorAPI(503, "No se pudo guardar la descripción")
    return emergencia_desde_fila(fila)


# Chat de la emergencia. La persona escribe desde la app y Cruz Roja contesta desde el panel.
# Usa la tabla mensaje_emergencia que ya está en la base. Tiene dos reglas (CHECK) que deciden cómo se guarda:
# - chk_mensaje_remitente: personal pide un remitente_personal_id de personal_cruz_roja. El panel entra con
#   una sola clave y no tiene cuentas de personal, así que lo del panel va como sistema, sin ids.
#   Lo de la persona va como usuario con su cuenta en remitente_usuario_id.
# - chk_mensaje_contenido: audio pide adjunto_url. La app solo manda la transcripción, no el archivo,
#   así que un audio se guarda como texto con lo que dijo.

# Lo que la API lee de la tabla. Un audio con archivo lo podría guardar otro sistema
CLASE_DE_TIPO = {"texto": "texto", "audio": "voz"}
CLASES_MENSAJE = {"texto", "voz"}
MAXIMO_MENSAJE = 1000
COLUMNAS_MENSAJE = "id, emergencia_id, remitente_tipo, remitente_usuario_id, tipo, contenido, creado_en"


@contextmanager
def operacion_mensajes():
    """Una transacción del chat. Un fallo de base se responde 503."""
    try:
        with engine.begin() as conn:
            yield conn
    except ErrorAPI:
        raise
    except IntegrityError:
        # dos envíos con el mismo id al mismo tiempo
        raise ErrorAPI(409, "Ese id de mensaje ya se usó")
    except SQLAlchemyError:
        logging.exception("No se pudo completar la operación del chat")
        raise ErrorAPI(503, "No se pudo completar la operación")


def leer_id_cliente(valor, mensaje: str) -> str:
    """El id que pone quien manda, para poder reintentar sin duplicar. Si no viene, se pone uno."""
    if valor is None:
        return str(uuid.uuid4())
    try:
        # el celular manda el UUID en mayúsculas, se guarda igual que los demás ids
        return str(uuid.UUID(str(valor)))
    except ValueError:
        raise ErrorAPI(422, mensaje)


def leer_mensaje_nuevo(datos: dict, clase_libre: bool) -> tuple[str, str, str]:
    """Saca id, clase y texto del body. El id lo pone quien manda para poder reintentar sin duplicar.
    Solo la app puede mandar audios ya pasados a texto, el panel siempre manda texto."""
    id_mensaje = leer_id_cliente(datos.get("id"), "El id del mensaje no es válido")
    clase = datos.get("clase", "texto") if clase_libre else "texto"
    if clase not in CLASES_MENSAJE:
        raise ErrorAPI(422, "La clase del mensaje no es válida")
    texto = datos.get("texto")
    if not isinstance(texto, str) or not texto.strip():
        raise ErrorAPI(422, "Escribe un mensaje")
    # a diferencia de la descripción, aquí se respetan los saltos de línea
    texto = texto.strip()
    if len(texto) > MAXIMO_MENSAJE:
        raise ErrorAPI(422, f"El mensaje puede tener hasta {MAXIMO_MENSAJE} caracteres")
    return id_mensaje, clase, texto


def emergencia_del_chat(conn, emergencia_id: str, usuario_id: str | None = None):
    """La emergencia del chat. Con usuario_id, solo si la pidió esa cuenta."""
    fila = conn.execute(
        text("SELECT id, usuario_id, estado, resuelta FROM emergencia WHERE id = :id"),
        {"id": emergencia_id},
    ).mappings().first()
    if fila is None or (usuario_id is not None and fila["usuario_id"] != usuario_id):
        raise ErrorAPI(404, "No se encontró la emergencia")
    return fila


def exigir_abierta(emergencia) -> None:
    """Una emergencia cerrada ya no recibe mensajes de nadie."""
    if emergencia["estado"] == "cerrada":
        raise ErrorAPI(409, "La emergencia ya se cerró")


def marcar_leidos(conn, emergencia, de_la_persona: bool) -> None:
    """Quien abre el chat lee lo que le mandó el otro lado. El panel lee lo de la persona y la app lo de Cruz Roja."""
    quien = "remitente_tipo = 'usuario'" if de_la_persona else "remitente_tipo <> 'usuario'"
    conn.execute(
        text(f"""
            UPDATE mensaje_emergencia
            SET leido_en = :ahora
            WHERE emergencia_id = :id AND leido_en IS NULL AND {quien}
        """),
        {"ahora": ahora(), "id": emergencia["id"]},
    )


def mensaje_desde_fila(fila) -> dict:
    """Pasa la fila a la forma de la API. Lo que escribió la persona es suyo, lo del personal y del sistema
    es de Cruz Roja. La base guarda milisegundos para que el orden no se revuelva,
    pero creado_en sale al segundo y con zona UTC, así el celular lo lee como ISO 8601."""
    return {
        "id": fila["id"],
        "emergencia_id": fila["emergencia_id"],
        "autor": "persona" if fila["remitente_tipo"] == "usuario" else "cruz_roja",
        "clase": CLASE_DE_TIPO[fila["tipo"]],
        "texto": fila["contenido"] or "",
        "creado_en": fila["creado_en"].replace(microsecond=0, tzinfo=timezone.utc),
    }


def mensajes_de(conn, emergencia) -> list[dict]:
    # la tabla también acepta imagen y ubicación, que ni la app ni el panel mandan todavía
    filas = conn.execute(
        text(f"""
            SELECT {COLUMNAS_MENSAJE}
            FROM mensaje_emergencia
            WHERE emergencia_id = :id AND tipo IN ('texto', 'audio')
            ORDER BY creado_en, id
        """),
        {"id": emergencia["id"]},
    ).mappings().all()
    return [mensaje_desde_fila(fila) for fila in filas]


def guardar_mensaje(conn, emergencia, usuario_id: str | None, id_mensaje: str, texto: str) -> dict:
    """Con usuario_id lo manda la persona, sin él lo manda el panel. Siempre se guarda como texto.
    Si ese id ya está guardado en la misma emergencia regresa el que ya estaba, así un reintento no duplica."""
    remitente_tipo = "usuario" if usuario_id else "sistema"
    previo = conn.execute(
        text(f"SELECT {COLUMNAS_MENSAJE} FROM mensaje_emergencia WHERE id = :id"),
        {"id": id_mensaje},
    ).mappings().first()
    if previo is not None:
        if (
            previo["emergencia_id"] != emergencia["id"]
            or previo["remitente_tipo"] != remitente_tipo
            or previo["remitente_usuario_id"] != usuario_id
            or previo["tipo"] not in CLASE_DE_TIPO
        ):
            raise ErrorAPI(409, "Ese id de mensaje ya se usó")
        return mensaje_desde_fila(previo)
    nuevo = {
        "id": id_mensaje,
        "emergencia_id": emergencia["id"],
        "remitente_tipo": remitente_tipo,
        "remitente_usuario_id": usuario_id,
        "tipo": "texto",
        "contenido": texto,
        "creado_en": ahora(),
    }
    conn.execute(
        text(f"""
            INSERT INTO mensaje_emergencia ({COLUMNAS_MENSAJE})
            VALUES (:id, :emergencia_id, :remitente_tipo, :remitente_usuario_id, :tipo, :contenido, :creado_en)
        """),
        nuevo,
    )
    return mensaje_desde_fila(nuevo)


@app.get(
    "/emergencias/{emergencia_id}/mensajes",
    response_model=list[MensajeRespuesta],
    dependencies=[Depends(clave_cruz_roja)],
)
def mensajes_para_cruz_roja(emergencia_id: str):
    """El chat de una emergencia para el panel, del más viejo al más nuevo.
    Lo que escribió la persona queda leído, así deja de contar en mensajes_sin_leer de GET /emergencias."""
    with operacion_mensajes() as conn:
        emergencia = emergencia_del_chat(conn, emergencia_id)
        marcar_leidos(conn, emergencia, de_la_persona=True)
        return mensajes_de(conn, emergencia)


@app.post(
    "/emergencias/{emergencia_id}/mensajes",
    response_model=MensajeRespuesta,
    status_code=201,
    dependencies=[Depends(clave_cruz_roja)],
)
def mensaje_de_cruz_roja(emergencia_id: str, datos: dict = Body(...)):
    """Cruz Roja le escribe a la persona desde el panel."""
    id_mensaje, _, texto = leer_mensaje_nuevo(datos, clase_libre=False)
    with operacion_mensajes() as conn:
        emergencia = emergencia_del_chat(conn, emergencia_id)
        # sin cuenta la app no tiene el id de su emergencia, así que nunca vería la respuesta
        if emergencia["usuario_id"] is None:
            raise ErrorAPI(409, "Esta emergencia se mandó sin cuenta, su app no puede recibir mensajes")
        exigir_abierta(emergencia)
        return guardar_mensaje(conn, emergencia, None, id_mensaje, texto)


@app.get("/usuarios/{usuario_id}/emergencias/{emergencia_id}/mensajes", response_model=ChatRespuesta)
def mensajes_para_la_persona(usuario_id: str, emergencia_id: str, token_id: str = Depends(usuario_actual)):
    """El chat de la emergencia para la app, incluidas las respuestas de Cruz Roja, y el estado de la emergencia.
    Con estado cerrada la app termina el chat. Lo de Cruz Roja queda leído."""
    exigir_propio(token_id, usuario_id)
    with operacion_mensajes() as conn:
        emergencia = emergencia_del_chat(conn, emergencia_id, usuario_id)
        marcar_leidos(conn, emergencia, de_la_persona=False)
        return {
            "estado": emergencia["estado"] or "abierta",
            "resuelta": bool(emergencia["resuelta"]),
            "mensajes": mensajes_de(conn, emergencia),
        }


@app.post(
    "/usuarios/{usuario_id}/emergencias/{emergencia_id}/mensajes",
    response_model=MensajeRespuesta,
    status_code=201,
)
def mensaje_de_la_persona(
    usuario_id: str, emergencia_id: str, datos: dict = Body(...), token_id: str = Depends(usuario_actual)
):
    """La persona le escribe a Cruz Roja desde la app, en texto o con un audio ya pasado a texto."""
    exigir_propio(token_id, usuario_id)
    id_mensaje, _, texto = leer_mensaje_nuevo(datos, clase_libre=True)
    with operacion_mensajes() as conn:
        emergencia = emergencia_del_chat(conn, emergencia_id, usuario_id)
        exigir_abierta(emergencia)
        return guardar_mensaje(conn, emergencia, usuario_id, id_mensaje, texto)


# Los anuncios viven en la tabla aviso. Un aviso con usuario_id null es para todas las cuentas y sale
# en Avisos de la app. Los que traen usuario_id son de una sola cuenta y no salen aquí.
# El título va hasta 120 aunque la columna aguante más, y el contenido hasta 500 como la columna.
MAXIMO_TITULO_ANUNCIO = 120
MAXIMO_ANUNCIO = 500
COLUMNAS_ANUNCIO = "id, titulo, contenido, creado_en"


def anuncio_desde_fila(fila) -> dict:
    # La app lee publicado_en como ISO 8601 con zona, por eso va en UTC
    return {
        "id": fila["id"],
        "titulo": fila["titulo"],
        "contenido": fila["contenido"],
        "publicado_en": fila["creado_en"].replace(microsecond=0, tzinfo=timezone.utc),
    }


@app.get("/anuncios", response_model=list[AnuncioRespuesta])
def listar_anuncios():
    """Avisos para todas las cuentas, el más nuevo primero. Son públicos, no piden token."""
    try:
        with engine.connect() as conn:
            filas = conn.execute(
                text(f"""
                    SELECT {COLUMNAS_ANUNCIO}
                    FROM aviso
                    WHERE usuario_id IS NULL
                    ORDER BY creado_en DESC, id
                    LIMIT 50
                """)
            ).mappings().all()
    except SQLAlchemyError:
        logging.exception("No se pudieron leer los anuncios")
        raise ErrorAPI(503, "No se pudo consultar la base de datos")
    return [anuncio_desde_fila(fila) for fila in filas]


@app.post(
    "/anuncios",
    response_model=AnuncioRespuesta,
    status_code=201,
    dependencies=[Depends(clave_cruz_roja)],
)
def publicar_anuncio(datos: dict = Body(...)):
    """Cruz Roja escribe un aviso desde el panel. Sale en Avisos de la app, igual para todas las cuentas.
    Se guarda en aviso sin usuario_id. Si llega otra vez el mismo id regresa el que ya estaba,
    así un reintento no lo publica dos veces."""
    id_anuncio = leer_id_cliente(datos.get("id"), "El id del anuncio no es válido")
    titulo = datos.get("titulo")
    if not isinstance(titulo, str) or not titulo.strip():
        raise ErrorAPI(422, "Escribe un título")
    # el título va en un renglón
    titulo = " ".join(titulo.split())
    if len(titulo) > MAXIMO_TITULO_ANUNCIO:
        raise ErrorAPI(422, f"El título puede tener hasta {MAXIMO_TITULO_ANUNCIO} caracteres")
    contenido = datos.get("contenido")
    if not isinstance(contenido, str) or not contenido.strip():
        raise ErrorAPI(422, "Escribe el anuncio")
    # el texto sí respeta los saltos de línea
    contenido = contenido.strip()
    if len(contenido) > MAXIMO_ANUNCIO:
        raise ErrorAPI(422, f"El anuncio puede tener hasta {MAXIMO_ANUNCIO} caracteres")

    try:
        with engine.begin() as conn:
            previo = conn.execute(
                text(f"SELECT {COLUMNAS_ANUNCIO} FROM aviso WHERE id = :id AND usuario_id IS NULL"),
                {"id": id_anuncio},
            ).mappings().first()
            if previo is not None:
                return anuncio_desde_fila(previo)
            nuevo = {"id": id_anuncio, "titulo": titulo, "contenido": contenido, "creado_en": ahora().replace(microsecond=0)}
            conn.execute(
                text("""
                    INSERT INTO aviso (id, usuario_id, titulo, contenido, creado_en)
                    VALUES (:id, NULL, :titulo, :contenido, :creado_en)
                """),
                nuevo,
            )
    except IntegrityError:
        # ese id ya es de un aviso de una sola cuenta
        raise ErrorAPI(409, "Ese id de anuncio ya se usó")
    except SQLAlchemyError:
        logging.exception("No se pudo publicar el anuncio")
        raise ErrorAPI(503, "No se pudo publicar el anuncio")
    return anuncio_desde_fila(nuevo)


@app.delete("/anuncios/{anuncio_id}", status_code=204, dependencies=[Depends(clave_cruz_roja)])
def borrar_anuncio(anuncio_id: str):
    """Cruz Roja quita un anuncio desde el panel y deja de salir en Avisos de la app.
    Solo borra avisos para todas las cuentas, nunca los de una cuenta.
    Borrar otra vez el mismo no falla, para que el panel pueda reintentar."""
    try:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM aviso WHERE id = :id AND usuario_id IS NULL"), {"id": anuncio_id})
    except SQLAlchemyError:
        logging.exception("No se pudo borrar el anuncio")
        raise ErrorAPI(503, "No se pudo borrar el anuncio")
    return Response(status_code=204)


# Citas. Usan el mismo token y la misma base que el resto de los endpoints.
ZONA_CITAS = ZoneInfo("America/Monterrey")
ESTADOS_CITA = {"programada", "realizada", "cancelada"}
LIMITES_CITA = {
    "nombre_doctor": 150,
    "especialidad_doctor": 100,
    "telefono_doctor": 15,
    "motivo": 255,
    "lugar": 255,
    "notas": 65535,
}
CAMPOS_CITA = set(LIMITES_CITA) | {"fecha_hora", "estado"}
ISO_CON_ZONA = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)
SELECT_CITAS = """
    SELECT id, usuario_id, nombre_doctor, especialidad_doctor, telefono_doctor,
           fecha_hora, motivo, lugar, estado, notas, creado_en, actualizado_en
    FROM cita
"""


def leer_id_cita(valor) -> str:
    """Acepta un UUID de cita. Otro valor no llega a la base."""
    if isinstance(valor, str):
        try:
            return str(uuid.UUID(valor))
        except ValueError:
            pass
    raise ErrorAPI(422, "El id de la cita no es valido")


def exigir_usuario_cita(token_id: str, usuario_id: str) -> None:
    """La ruta tiene que ser la cuenta del token y un UUID."""
    exigir_propio(token_id, usuario_id)
    try:
        if len(usuario_id) == 36 and str(uuid.UUID(usuario_id)) == usuario_id.lower():
            return
    except ValueError:
        pass
    raise ErrorAPI(422, "El id del usuario no es valido")


def leer_instante_cita(valor, campo: str) -> datetime:
    """Exige offset; convierte el instante a Monterrey antes de quitar la zona."""
    mensaje = f"{campo} debe ser ISO8601 con offset explicito, por ejemplo 2026-10-22T09:00:00-06:00"
    if not isinstance(valor, str) or not ISO_CON_ZONA.fullmatch(valor) or valor.endswith("-00:00"):
        raise ErrorAPI(422, mensaje)
    try:
        local = datetime.fromisoformat(valor.replace("Z", "+00:00")).astimezone(ZONA_CITAS)
    except (ValueError, OverflowError):
        raise ErrorAPI(422, mensaje)
    if local.year < 1000:
        raise ErrorAPI(422, f"{campo} esta fuera del rango DATETIME")
    return local.replace(tzinfo=None)


def leer_cambios_cita(datos: dict, *, nueva: bool = False) -> dict:
    """Deja solo los campos editables de una cita, ya recortados."""
    permitidos = CAMPOS_CITA | ({"id"} if nueva else set())
    if set(datos) - permitidos:
        raise ErrorAPI(422, "Hay campos desconocidos o inmutables en la cita")
    if nueva and not {"nombre_doctor", "fecha_hora"} <= set(datos):
        raise ErrorAPI(422, "nombre_doctor y fecha_hora son obligatorios")
    cambios = {}
    for campo, limite in LIMITES_CITA.items():
        if campo not in datos:
            continue
        valor = datos[campo]
        if valor is None and campo != "nombre_doctor":
            cambios[campo] = None
            continue
        if not isinstance(valor, str):
            raise ErrorAPI(422, f"{campo} debe ser texto")
        valor = valor.strip()
        if campo == "nombre_doctor" and not valor:
            raise ErrorAPI(422, "El nombre del doctor es obligatorio")
        if len(valor) > limite or (campo == "notas" and len(valor.encode("utf-8")) > limite):
            raise ErrorAPI(422, f"{campo} es demasiado largo")
        cambios[campo] = valor or None
    if "fecha_hora" in datos:
        # El DATETIME existente no tiene precision fraccionaria.
        cambios["fecha_hora"] = leer_instante_cita(datos["fecha_hora"], "fecha_hora").replace(microsecond=0)
    if "estado" in datos:
        if not isinstance(datos["estado"], str) or datos["estado"] not in ESTADOS_CITA:
            raise ErrorAPI(422, "El estado debe ser programada, realizada o cancelada")
        cambios["estado"] = datos["estado"]
    return cambios


def cuenta_activa_cita(conn, usuario_id: str) -> None:
    """La cita solo se toca si la cuenta existe y sigue activa."""
    activo = conn.execute(
        text("SELECT activo FROM usuario WHERE id = :usuario_id"), {"usuario_id": usuario_id}
    ).scalar()
    if activo is None:
        raise ErrorAPI(404, "No existe esa cuenta")
    if not int(activo):
        raise ErrorAPI(403, "La cuenta esta inactiva")


def consulta_citas(sql: str):
    """Marca las fechas para que no se lean como texto."""
    return text(sql).columns(fecha_hora=DateTime(), creado_en=DateTime(), actualizado_en=DateTime())


def respuesta_cita(fila) -> dict:
    """fecha_hora sale en Monterrey; la auditoría sale en UTC."""
    return dict(
        fila,
        fecha_hora=fila["fecha_hora"].replace(tzinfo=ZONA_CITAS),
        creado_en=fila["creado_en"].replace(tzinfo=timezone.utc),
        actualizado_en=fila["actualizado_en"].replace(tzinfo=timezone.utc),
    )


def cita_del_usuario(conn, usuario_id: str, cita_id: str):
    """Una cita de otra cuenta responde como si no existiera."""
    fila = conn.execute(
        consulta_citas(SELECT_CITAS + " WHERE usuario_id = :usuario_id AND id = :id"),
        {"usuario_id": usuario_id, "id": cita_id},
    ).mappings().first()
    if fila is None:
        raise ErrorAPI(404, "No existe esa cita")
    return fila


@contextmanager
def operacion_citas():
    """Una transacción de citas. Un fallo de base se responde 503."""
    try:
        with engine.begin() as conn:
            yield conn
    except SQLAlchemyError:
        logging.exception("No se pudo completar la operacion de citas")
        raise ErrorAPI(503, "No se pudo completar la operacion")


@app.get("/usuarios/{usuario_id}/citas", response_model=list[CitaRespuesta])
def listar_citas(
    usuario_id: str,
    desde: str | None = None,
    hasta: str | None = None,
    token_id: str = Depends(usuario_actual),
):
    """Citas de la cuenta, de la más próxima a la más lejana."""
    exigir_usuario_cita(token_id, usuario_id)
    params = {"usuario_id": usuario_id}
    condiciones = ["usuario_id = :usuario_id"]
    for campo, valor, operador in (("desde", desde, ">="), ("hasta", hasta, "<")):
        if valor is not None:
            params[campo] = leer_instante_cita(valor, campo)
            condiciones.append(f"fecha_hora {operador} :{campo}")
    if desde is not None and hasta is not None and params["desde"] >= params["hasta"]:
        raise ErrorAPI(422, "desde debe ser anterior a hasta")
    query = consulta_citas(
        SELECT_CITAS + " WHERE " + " AND ".join(condiciones) + " ORDER BY fecha_hora, id"
    ).bindparams(*(bindparam(campo, type_=DateTime()) for campo in ("desde", "hasta") if campo in params))
    with operacion_citas() as conn:
        cuenta_activa_cita(conn, usuario_id)
        filas = conn.execute(query, params).mappings().all()
        return [respuesta_cita(fila) for fila in filas]


@app.post("/usuarios/{usuario_id}/citas", response_model=CitaRespuesta, status_code=201)
def crear_cita(usuario_id: str, datos: dict = Body(...), token_id: str = Depends(usuario_actual)):
    """Crea la cita. Si el celular manda id, se guarda ese mismo."""
    exigir_usuario_cita(token_id, usuario_id)
    cambios = leer_cambios_cita(datos, nueva=True)
    cita_id = leer_id_cita(datos["id"]) if "id" in datos else str(uuid.uuid4())
    momento = ahora().replace(microsecond=0)
    nueva = {campo: None for campo in LIMITES_CITA}
    nueva.update(cambios)
    nueva.update(
        id=cita_id, usuario_id=usuario_id, creado_en=momento, actualizado_en=momento,
        estado=cambios.get("estado", "programada"),
    )
    with operacion_citas() as conn:
        cuenta_activa_cita(conn, usuario_id)
        try:
            conn.execute(
                text("""
                    INSERT INTO cita (
                        id, usuario_id, nombre_doctor, especialidad_doctor, telefono_doctor,
                        fecha_hora, motivo, lugar, estado, notas, creado_en, actualizado_en
                    ) VALUES (
                        :id, :usuario_id, :nombre_doctor, :especialidad_doctor, :telefono_doctor,
                        :fecha_hora, :motivo, :lugar, :estado, :notas, :creado_en, :actualizado_en
                    )
                """).bindparams(*(bindparam(campo, type_=DateTime()) for campo in (
                    "fecha_hora", "creado_en", "actualizado_en"
                ))),
                nueva,
            )
        except IntegrityError as exc:
            # MySQL 1062 y SQLite PRIMARYKEY/UNIQUE, incluso ante inserciones concurrentes.
            if (getattr(exc.orig, "args", (None,))[0] == 1062
                    or getattr(exc.orig, "sqlite_errorcode", None) in (1555, 2067)):
                raise ErrorAPI(409, "Esa cita ya esta registrada")
            raise
        return respuesta_cita(cita_del_usuario(conn, usuario_id, cita_id))


@app.get("/usuarios/{usuario_id}/citas/{cita_id}", response_model=CitaRespuesta)
def obtener_cita(usuario_id: str, cita_id: str, token_id: str = Depends(usuario_actual)):
    """Una cita de esta cuenta."""
    exigir_usuario_cita(token_id, usuario_id)
    cita_id = leer_id_cita(cita_id)
    with operacion_citas() as conn:
        cuenta_activa_cita(conn, usuario_id)
        return respuesta_cita(cita_del_usuario(conn, usuario_id, cita_id))


@app.patch("/usuarios/{usuario_id}/citas/{cita_id}", response_model=CitaRespuesta)
def actualizar_cita(
    usuario_id: str, cita_id: str, datos: dict = Body(...), token_id: str = Depends(usuario_actual),
):
    """Cambia solo los campos que llegaron en el body."""
    exigir_usuario_cita(token_id, usuario_id)
    cita_id = leer_id_cita(cita_id)
    cambios = leer_cambios_cita(datos)
    with operacion_citas() as conn:
        cuenta_activa_cita(conn, usuario_id)
        cita_del_usuario(conn, usuario_id, cita_id)
        if cambios:
            cambios["actualizado_en"] = ahora().replace(microsecond=0)
            # Las columnas vienen de leer_cambios_cita, nunca de claves arbitrarias del cliente.
            asignaciones = ", ".join(f"{campo} = :{campo}" for campo in cambios)
            query = text(
                f"UPDATE cita SET {asignaciones} WHERE usuario_id = :usuario_id AND id = :id"
            ).bindparams(*(bindparam(campo, type_=DateTime()) for campo in (
                "fecha_hora", "actualizado_en"
            ) if campo in cambios))
            conn.execute(query, {**cambios, "usuario_id": usuario_id, "id": cita_id})
        return respuesta_cita(cita_del_usuario(conn, usuario_id, cita_id))


@app.delete("/usuarios/{usuario_id}/citas/{cita_id}", status_code=204)
def borrar_cita(usuario_id: str, cita_id: str, token_id: str = Depends(usuario_actual)):
    """Borra la cita. La medicina que salió de ella se queda, sin esa cita."""
    exigir_usuario_cita(token_id, usuario_id)
    cita_id = leer_id_cita(cita_id)
    with operacion_citas() as conn:
        cuenta_activa_cita(conn, usuario_id)
        cita_del_usuario(conn, usuario_id, cita_id)
        # La FK existente medicina.cita_id ON DELETE SET NULL conserva las medicinas.
        conn.execute(
            text("DELETE FROM cita WHERE usuario_id = :usuario_id AND id = :id"),
            {"usuario_id": usuario_id, "id": cita_id},
        )
    return Response(status_code=204)
