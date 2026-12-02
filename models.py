# Forma del JSON que entra y sale

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class ContactoRespuesta(BaseModel):
    # Contacto de la cuenta
    id: str
    nombre: str
    telefono: str
    parentesco: str


class HistorialRespuesta(BaseModel):
    id: str | None = None
    tipo_sangre: str | None = None # null = no se
    alergias: str = ""
    notas: str = ""
    enfermedades: list[str]
    antecedentes: list[str]


class UsuarioRespuesta(BaseModel):
    """Cuenta lista para rehidratar la app. Nunca incluye la contraseña ni su hash."""

    id: str
    telefono: str
    correo: str = ""
    nombre: str
    apellido_paterno: str
    apellido_materno: str | None = None
    fecha_nacimiento: str | None = None
    activo: int
    historial: HistorialRespuesta
    contactos: list[ContactoRespuesta]


class SesionRespuesta(BaseModel):
    # Token de 7 días y la misma ficha que GET /usuarios/{id}
    token: str
    usuario: UsuarioRespuesta


class RecetaInfo(BaseModel):
    # Cita de la que salió la medicina
    cita_id: str
    doctor: str
    fecha: datetime


class CitaRespuesta(BaseModel):
    id: str
    usuario_id: str
    nombre_doctor: str
    especialidad_doctor: str | None
    telefono_doctor: str | None
    fecha_hora: datetime # usa offset de Monterrey
    motivo: str | None
    lugar: str | None
    estado: Literal["programada", "realizada", "cancelada"]
    notas: str | None
    creado_en: datetime
    actualizado_en: datetime


class MedicinaRespuesta(BaseModel):
    # Medicina guardada, con las enfermedades para las que se toma y su receta si existe
    id: str
    nombre: str
    dosis: str | None
    indicaciones: str | None
    enfermedades: list[str]
    receta: RecetaInfo | None
    creado_en: datetime


class MedicinaEmergencia(BaseModel):
    nombre: str
    dosis: str | None = None


class ContactoEmergencia(BaseModel):
    nombre: str
    telefono: str
    parentesco: str = ""


class DatosEmergencia(BaseModel):
    # Copia de la ficha guardada con la emergencia
    nombre: str
    telefono: str | None = None
    alergias: str
    tipo_sangre: str | None
    contacto: str | None # su primer contacto

    # El resto del historial para que Cruz Roja lo despliegue en el panel
    fecha_nacimiento: str | None = None
    enfermedades: list[str] | None = None
    antecedentes: list[str] | None = None
    notas: str | None = None
    medicinas: list[MedicinaEmergencia] | None = None
    contactos: list[ContactoEmergencia] | None = None


class EmergenciaRespuesta(BaseModel):
    # Emergencia guardada. El celular solo mandó latitud, longitud y telefono_llamado
    id: str
    usuario_id: str | None
    latitud: float
    longitud: float
    telefono_llamado: str
    origen: str | None = None  # "telefono" o "reloj"
    datos_enviados: DatosEmergencia
    creado_en: datetime
    # Lo que la persona contó con su voz después de pedir ayuda, resumido y confirmado por ella
    descripcion: str | None = None
    transcripcion: str | None = None # lo que dijo tal cual
    descrita_en: datetime | None = None
    # abierta, asignada, en_camino, atendida o cerrada. La cierra Cruz Roja desde el panel
    estado: str | None = None
    cerrada_en: datetime | None = None
    # Lo que escribió la persona en el chat y nadie del panel ha abierto
    mensajes_sin_leer: int = 0
    # Cruz Roja la marca como resuelta para quitarla de la vista del panel. Sigue en la base
    resuelta: bool = False


class MensajeRespuesta(BaseModel):
    # Un mensaje del chat de una emergencia, entre la persona y Cruz Roja
    id: str
    emergencia_id: str
    autor: Literal["persona", "cruz_roja"]
    clase: Literal["texto", "voz"]  # voz es un audio que la app ya pasó a texto
    texto: str
    creado_en: datetime  # UTC


class ChatRespuesta(BaseModel):
    # Lo que lee la app: el estado de su emergencia y el chat. Con estado cerrada la app termina el chat
    estado: str
    # Las que el panel marcó resueltas antes de que eso las cerrara: la app también termina el chat
    resuelta: bool = False
    mensajes: list[MensajeRespuesta]


class AnuncioRespuesta(BaseModel):
    # Noticia del tablero de la app, es la misma para todas las cuentas
    id: str
    titulo: str
    contenido: str
    publicado_en: datetime
