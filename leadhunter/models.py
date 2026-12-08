"""Modelo de datos.

Dos decisiones que valen la pena explicar:

1. `estado` y `diagnostico` son columnas separadas. `estado` es dónde está el
   lead en el pipeline; `diagnostico` es qué le encontramos. Meterlos en un solo
   enum (NUEVO -> SIN_WEB -> AUDITADO) hace que al avanzar de estado pierdas
   el hallazgo, y después no podés responder "¿cuántos sin-web auditados hay?".

2. El teléfono vive en su propia tabla. Una cadena con 5 sucursales son 5
   place_id distintos y UN solo número: los cinco leads quedan en la base y
   apuntan al mismo `Contacto`, así se ve que son el mismo dueño.
"""

from datetime import UTC, date, datetime
from enum import StrEnum

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import (
    Enum as SAEnum,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def ahora() -> datetime:
    return datetime.now(UTC)


# JSONB en Postgres, JSON común en SQLite (para poder testear sin red).
JSONFlexible = JSON().with_variant(JSONB, "postgresql")
# Same, but None is SQL NULL instead of the JSON value 'null'. The Google data
# uses it so "purged" is a plain IS NULL in both engines.
JSONNulable = JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql")


class Base(DeclarativeBase):
    pass


class Fuente(StrEnum):
    """De dónde salió el prospecto."""

    GOOGLE = "google"
    OVERPASS = "overpass"
    OVERTURE = "overture"
    MANUAL = "manual"


class EstadoLead(StrEnum):
    """Dónde está el lead en el pipeline. Ortogonal al diagnóstico."""

    NUEVO = "NUEVO"  # descubierto, sin auditar
    AUDITADO = "AUDITADO"  # ya sabemos qué le pasa
    ERROR_AUDITORIA = "ERROR_AUDITORIA"  # falló la auditoría, reintentable
    SIN_CONTACTO = "SIN_CONTACTO"  # sin teléfono, email ni perfil: inservible
    # Tiene web y anda: no hay nada que venderle del producto de hoy. No se
    # archiva en `vistos` —que guarda seis campos y borra nombre, teléfono,
    # dirección y URL— por dos motivos: es el mercado del producto de
    # remodelación de web vieja, y es el único segmento del embudo con prueba
    # positiva de que el negocio existe (el servidor contestó, alguien paga el
    # hosting). Recuperarlos después cuesta volver a barrer la ciudad entera;
    # guardarlos cuesta unos KB.
    NO_VENDIBLE = "NO_VENDIBLE"


# Estados en los que el lead ya no se toca más.
ESTADOS_TERMINALES = {
    EstadoLead.SIN_CONTACTO,
    EstadoLead.NO_VENDIBLE,
}


class Diagnostico(StrEnum):
    """Qué le encontramos. Ordenado de mejor a peor oportunidad comercial."""

    SOLO_REDES = "SOLO_REDES"  # su "web" es un Instagram/Facebook: el mejor lead
    SIN_WEB = "SIN_WEB"  # no tiene nada
    WEB_CAIDA = "WEB_CAIDA"  # tiene dominio pero no responde / 4xx / 5xx
    WEB_DEFICIENTE = "WEB_DEFICIENTE"  # anda, pero con problemas medibles
    # Anda bien y no tiene nada roto, pero está hecha hace más de una década:
    # Flash, tablas de maquetación, jQuery 1, un footer que dice © 2011. No es
    # lead del producto de hoy —ya tiene web— sino del de remodelación. Las
    # señales y el umbral están en `auditoria/antiguedad.py`.
    WEB_VIEJA = "WEB_VIEJA"
    WEB_OK = "WEB_OK"  # no es lead


# Cuanto más bajo el número, mejor la oportunidad. Sirve para priorizar la cola.
PRIORIDAD_DIAGNOSTICO: dict[Diagnostico, int] = {
    Diagnostico.SOLO_REDES: 0,
    Diagnostico.SIN_WEB: 1,
    Diagnostico.WEB_CAIDA: 2,
    Diagnostico.WEB_DEFICIENTE: 3,
    # Abajo de todos los vendibles y arriba de WEB_OK. El motivo no es que sea
    # peor negocio, sino que es OTRO negocio: para el producto que se vende hoy
    # —hacerle una web a quien no tiene— un WEB_VIEJA es el peor lead posible,
    # porque ya tiene una y le funciona.
    #
    # Lo que lo pone por encima de WEB_OK es que es el único segmento del embudo
    # con vida probada: el servidor contestó y alguien está pagando el hosting.
    # SOLO_REDES y SIN_WEB, que van primeros, no prueban absolutamente nada
    # sobre si el negocio sigue abierto (ver el enum `Vitalidad`).
    #
    # Cuando exista la cola del producto de remodelación, este número no va a
    # servir para ordenarla: ahí WEB_VIEJA es el 0 y el resto no entra. Son dos
    # colas distintas sobre la misma base, no una sola con otro orden.
    Diagnostico.WEB_VIEJA: 4,
    Diagnostico.WEB_OK: 99,
}


class Vitalidad(StrEnum):
    """Cuánta prueba tenemos de que el negocio todavía existe.

    Es un eje distinto de `Diagnostico`, y además está inversamente correlacionado
    con él: los dos diagnósticos que el sistema manda primero (SOLO_REDES, SIN_WEB)
    son justamente los que no prueban nada, y WEB_DEFICIENTE —el peor rankeado de
    los vendibles— es el único donde el servidor contestó.

    Una sola columna ordenada, y no dos booleanos, por dos motivos:

    1. El consumidor hace una sola pregunta: "¿a éste ya sé que está vivo?".
       Con booleanos esa pregunta es un OR que hay que repetir en cada query.
    2. El `businessStatus` de Google no es un tercer booleano: su respuesta
       puede ser *negativa* (CLOSED_PERMANENTLY), y un OR de booleanos
       no puede expresar "sabemos que está cerrado". Un enum sí.

    Ordenado de menos a más evidencia. Los dos valores de Google salen del
    `businessStatus` que devuelve Places al prospectar.
    """

    DESCONOCIDA = "DESCONOCIDA"  # todavía no se auditó: no miramos nada
    SIN_SENIAL = "SIN_SENIAL"  # se auditó y no hubo ninguna prueba de vida
    # El servidor contestó, así que alguien está pagando el hosting. Es prueba
    # positiva, pero la más débil de las dos: un dominio parkeado o con
    # renovación automática también contesta.
    WEB_RESPONDE = "WEB_RESPONDE"
    # Hay un link wa.me publicado en la web. Prueba las dos cosas a la vez —el
    # sitio respondió *y* el canal por el que vamos a escribir está publicado—,
    # por eso va arriba de WEB_RESPONDE.
    WHATSAPP_PUBLICADO = "WHATSAPP_PUBLICADO"
    # --- Estado del local según Google Places (`businessStatus`) ---
    # Open, but nothing recent proves it: Google marks OPERATIONAL anything not
    # reported closed (1,422 of 1,496 leads in San Pedro), so on its own it is
    # weaker than a website that answers.
    GOOGLE_ABIERTO = "GOOGLE_ABIERTO"
    GOOGLE_CERRADO = "GOOGLE_CERRADO"
    # Open and with a Google review published in the last `DIAS_ACTIVO` days:
    # a customer was there recently. The strongest evidence we have (571 of
    # 1,496 in San Pedro).
    GOOGLE_ACTIVO = "GOOGLE_ACTIVO"


# Days since the latest Google review for a lead to count as GOOGLE_ACTIVO.
DIAS_ACTIVO = 365

# From less to more evidence that the business is alive. The panel filter means
# "this value or better", and the audit keeps the better of what it finds and
# what Google said. GOOGLE_CERRADO is outside the scale: it is evidence of the
# opposite.
ESCALA_VITALIDAD = [
    Vitalidad.DESCONOCIDA,
    Vitalidad.SIN_SENIAL,
    Vitalidad.GOOGLE_ABIERTO,
    Vitalidad.WEB_RESPONDE,
    Vitalidad.WHATSAPP_PUBLICADO,
    Vitalidad.GOOGLE_ACTIVO,
]


# Vitalidad que ya cuenta como "probada": hay evidencia positiva de que el
# negocio sigue abierto.
VITALIDAD_PROBADA = {
    Vitalidad.WEB_RESPONDE,
    Vitalidad.WHATSAPP_PUBLICADO,
    Vitalidad.GOOGLE_ABIERTO,
    Vitalidad.GOOGLE_ACTIVO,
}


# Los diagnósticos que son oportunidad para el producto de hoy (hacerle una web
# a quien no tiene o la tiene rota). Todo lo que queda afuera se conserva entero
# en `leads` con estado NO_VENDIBLE. Ver `auditoria/proceso.py`.
#
# WEB_VIEJA queda AFUERA a propósito, y no por ser mal lead: es el único con
# vida probada, pero es el mercado de otro producto (remodelación). Es un
# segmento identificado y consultable (`leadhunter leads --diagnostico
# WEB_VIEJA`, y el filtro del panel).
DIAGNOSTICOS_VENDIBLES = {
    Diagnostico.SOLO_REDES,
    Diagnostico.SIN_WEB,
    Diagnostico.WEB_CAIDA,
    Diagnostico.WEB_DEFICIENTE,
}


def _enum_col(enum_cls: type[StrEnum]):
    """Enum guardado como VARCHAR sin CHECK constraint.

    Da la ergonomía del enum en Python sin que agregar un estado nuevo requiera
    migrar un constraint. En un proyecto que recién arranca los estados cambian
    seguido.
    """
    return SAEnum(
        enum_cls,
        native_enum=False,
        create_constraint=False,
        values_callable=lambda e: [m.value for m in e],
        length=30,
    )


class Contacto(Base):
    """Un número de teléfono. Uno solo, aunque lo compartan varios locales.

    Varios leads con el mismo número apuntan a la misma fila: así se ve que son
    el mismo dueño sin perder ninguno de los locales.
    """

    __tablename__ = "contactos"

    id: Mapped[int] = mapped_column(primary_key=True)

    # E.164 normalizado: +5491123456789
    telefono_e164: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    es_movil: Mapped[bool] = mapped_column(Boolean, default=False)

    # De dónde sacamos el número: "google", "wa_link_web", "html_web", "osm"
    origen: Mapped[str] = mapped_column(String(30), default="desconocido")

    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)

    leads: Mapped[list["Lead"]] = relationship(back_populates="contacto")

    @property
    def ambiguo(self) -> bool:
        """No sabemos si es celular o línea fija. Ver `telefono.es_ambiguo_ar`."""
        from .auditoria.telefono import es_ambiguo_ar

        return not self.es_movil and es_ambiguo_ar(self.telefono_e164)

    @property
    def telefono_para_whatsapp(self) -> str:
        """Ante la duda, la variante móvil: es la que tiene chance de funcionar."""
        from .auditoria.telefono import variante_whatsapp

        return variante_whatsapp(self.telefono_e164)

    @property
    def link_whatsapp_base(self) -> str:
        """wa.me quiere el número sin el '+'."""
        return f"https://wa.me/{self.telefono_para_whatsapp.lstrip('+')}"

    def __repr__(self) -> str:
        return f"<Contacto {self.telefono_e164} movil={self.es_movil}>"


class ContactoEmail(Base):
    """Una dirección de email. Igual que `Contacto` pero para el email.

    Una sola fila por dirección, aunque la publiquen varios locales.
    """

    __tablename__ = "contactos_email"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    origen: Mapped[str] = mapped_column(String(30), default="desconocido")

    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)

    leads: Mapped[list["Lead"]] = relationship(back_populates="contacto_email")

    def __repr__(self) -> str:
        return f"<ContactoEmail {self.email}>"


class Lead(Base):
    """Un negocio prospectado.

    Ojo con la retención: los campos marcados como "dato del proveedor" vienen de
    Google y sus ToS no permiten cachearlos más de 30 días (el place_id es la
    excepción explícita, ese se puede guardar para siempre). Por eso existe
    `datos_refrescados_en` y la purga manual (`leadhunter purgar`). Nuestro
    diagnóstico y el estado del lead son datos propios y no caducan.
    """

    __tablename__ = "leads"
    __table_args__ = (
        # El anti-duplicados de verdad. place_id es estable; el nombre no
        # ("Gimnasio Olimpo" / "Gym Olimpo" / "Olimpo Fitness" son el mismo local).
        UniqueConstraint("fuente", "place_id", name="uq_lead_fuente_place"),
        Index("ix_lead_estado_prioridad", "estado", "prioridad"),
        Index("ix_lead_rubro_ciudad", "rubro", "ciudad"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    # --- Identidad (permanente, no caduca) ---
    fuente: Mapped[Fuente] = mapped_column(_enum_col(Fuente))
    place_id: Mapped[str] = mapped_column(String(255), index=True)

    # --- Datos del proveedor (caducan a los 30 días si fuente=google) ---
    nombre: Mapped[str | None] = mapped_column(String(300))
    direccion: Mapped[str | None] = mapped_column(String(500))
    telefono_original: Mapped[str | None] = mapped_column(String(50))
    sitio_web: Mapped[str | None] = mapped_column(String(500))
    datos_refrescados_en: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=ahora
    )

    # --- Ficha completa de Google Places (dato del proveedor: caduca a los 30
    # días como el resto). Una columna por valor de la respuesta; ver `FICHA`
    # en `prospeccion/google_places.py`, que dice de dónde sale cada una, y
    # `COLUMNAS_FICHA_GOOGLE` abajo. Los booleanos son NULL cuando Google no
    # lo informa: "no sabemos" no es "no".
    # Pro
    direccion_corta: Mapped[str | None] = mapped_column(Text, default=None)
    codigo_postal: Mapped[str | None] = mapped_column(String(20), default=None)
    localidad: Mapped[str | None] = mapped_column(Text, default=None)
    provincia: Mapped[str | None] = mapped_column(Text, default=None)
    plus_code: Mapped[str | None] = mapped_column(Text, default=None)
    estado_negocio: Mapped[str | None] = mapped_column(String(30), default=None)
    tipo_principal: Mapped[str | None] = mapped_column(String(80), default=None)
    tipo_principal_nombre: Mapped[str | None] = mapped_column(Text, default=None)
    tipos: Mapped[list | None] = mapped_column(JSONNulable, default=None)
    sin_local: Mapped[bool | None] = mapped_column(Boolean, default=None)
    fecha_apertura: Mapped[date | None] = mapped_column(Date, default=None)
    zona_horaria: Mapped[str | None] = mapped_column(String(60), default=None)
    google_maps_uri: Mapped[str | None] = mapped_column(Text, default=None)
    cantidad_fotos: Mapped[int | None] = mapped_column(Integer, default=None)
    acceso_silla_entrada: Mapped[bool | None] = mapped_column(Boolean, default=None)
    acceso_silla_estacionamiento: Mapped[bool | None] = mapped_column(Boolean, default=None)
    acceso_silla_banio: Mapped[bool | None] = mapped_column(Boolean, default=None)
    acceso_silla_asientos: Mapped[bool | None] = mapped_column(Boolean, default=None)
    # Enterprise
    telefono_nacional: Mapped[str | None] = mapped_column(String(50), default=None)
    calificacion: Mapped[float | None] = mapped_column(Float, default=None)
    cantidad_resenas: Mapped[int | None] = mapped_column(Integer, default=None)
    nivel_precio: Mapped[str | None] = mapped_column(String(40), default=None)
    precio_desde: Mapped[float | None] = mapped_column(Float, default=None)
    precio_hasta: Mapped[float | None] = mapped_column(Float, default=None)
    precio_moneda: Mapped[str | None] = mapped_column(String(3), default=None)
    # {"regulares": regularOpeningHours, "actuales": currentOpeningHours}
    horarios: Mapped[dict | None] = mapped_column(JSONNulable, default=None)
    # Enterprise + Atmosphere
    resumen_editorial: Mapped[str | None] = mapped_column(Text, default=None)
    resumen_generativo: Mapped[str | None] = mapped_column(Text, default=None)
    resumen_resenas: Mapped[str | None] = mapped_column(Text, default=None)
    admite_perros: Mapped[bool | None] = mapped_column(Boolean, default=None)
    retiro_en_vereda: Mapped[bool | None] = mapped_column(Boolean, default=None)
    delivery: Mapped[bool | None] = mapped_column(Boolean, default=None)
    consumo_en_local: Mapped[bool | None] = mapped_column(Boolean, default=None)
    apto_ninos: Mapped[bool | None] = mapped_column(Boolean, default=None)
    apto_grupos: Mapped[bool | None] = mapped_column(Boolean, default=None)
    musica_en_vivo: Mapped[bool | None] = mapped_column(Boolean, default=None)
    mesas_afuera: Mapped[bool | None] = mapped_column(Boolean, default=None)
    acepta_reservas: Mapped[bool | None] = mapped_column(Boolean, default=None)
    tiene_banio: Mapped[bool | None] = mapped_column(Boolean, default=None)
    para_llevar: Mapped[bool | None] = mapped_column(Boolean, default=None)
    sirve_desayuno: Mapped[bool | None] = mapped_column(Boolean, default=None)
    sirve_almuerzo: Mapped[bool | None] = mapped_column(Boolean, default=None)
    sirve_cena: Mapped[bool | None] = mapped_column(Boolean, default=None)
    sirve_brunch: Mapped[bool | None] = mapped_column(Boolean, default=None)
    sirve_cafe: Mapped[bool | None] = mapped_column(Boolean, default=None)
    sirve_postres: Mapped[bool | None] = mapped_column(Boolean, default=None)
    sirve_cerveza: Mapped[bool | None] = mapped_column(Boolean, default=None)
    sirve_vino: Mapped[bool | None] = mapped_column(Boolean, default=None)
    sirve_cocteles: Mapped[bool | None] = mapped_column(Boolean, default=None)
    sirve_vegetariano: Mapped[bool | None] = mapped_column(Boolean, default=None)
    menu_infantil: Mapped[bool | None] = mapped_column(Boolean, default=None)
    para_ver_deportes: Mapped[bool | None] = mapped_column(Boolean, default=None)
    acepta_tarjeta_credito: Mapped[bool | None] = mapped_column(Boolean, default=None)
    acepta_tarjeta_debito: Mapped[bool | None] = mapped_column(Boolean, default=None)
    solo_efectivo: Mapped[bool | None] = mapped_column(Boolean, default=None)
    acepta_pago_nfc: Mapped[bool | None] = mapped_column(Boolean, default=None)
    estacionamiento_gratis: Mapped[bool | None] = mapped_column(Boolean, default=None)
    estacionamiento_pago: Mapped[bool | None] = mapped_column(Boolean, default=None)
    estacionamiento_calle_gratis: Mapped[bool | None] = mapped_column(Boolean, default=None)
    estacionamiento_calle_pago: Mapped[bool | None] = mapped_column(Boolean, default=None)
    estacionamiento_valet: Mapped[bool | None] = mapped_column(Boolean, default=None)
    cochera_gratis: Mapped[bool | None] = mapped_column(Boolean, default=None)
    cochera_paga: Mapped[bool | None] = mapped_column(Boolean, default=None)
    # La respuesta entera de Google para este lugar, tal cual: el respaldo de
    # lo que hoy no tiene columna.
    datos_google: Mapped[dict | None] = mapped_column(JSONNulable, default=None)

    # Una fila por reseña. Se reemplazan enteras en cada barrido y se borran
    # con la purga y con el lead.
    resenas: Mapped[list["Resena"]] = relationship(
        back_populates="lead", cascade="all, delete-orphan"
    )

    # --- Nuestra clasificación (permanente) ---
    rubro: Mapped[str] = mapped_column(String(100), index=True)
    ciudad: Mapped[str] = mapped_column(String(120), index=True)
    lat: Mapped[float | None] = mapped_column(Float)
    lon: Mapped[float | None] = mapped_column(Float)

    estado: Mapped[EstadoLead] = mapped_column(
        _enum_col(EstadoLead), default=EstadoLead.NUEVO, index=True
    )
    diagnostico: Mapped[Diagnostico | None] = mapped_column(_enum_col(Diagnostico), default=None)

    # Señales medibles que justifican el diagnóstico.
    # Ej: {"sin_viewport": true, "segundos_carga": 12.4, "https": false}
    detalle_diagnostico: Mapped[dict | None] = mapped_column(JSONFlexible, default=None)

    # `prioridad` es el eje "oportunidad": qué tan vendible es lo que le
    # encontramos. Es lo único que ordenaba la cola hasta ahora.
    prioridad: Mapped[int] = mapped_column(Integer, default=99, index=True)

    # --- Eje "calidad de ficha": qué tan completa y confiable es la entrada ---
    #
    # Va aparte de `prioridad` a propósito, sin mezclarse en un solo número. Son
    # dos preguntas distintas ("¿le puedo vender algo?" y "¿la ficha es
    # confiable?") y colapsarlas hace imposible explicar por qué un lead está
    # donde está. El orden de las colas es `prioridad ASC, puntaje_ficha DESC`:
    # el diagnóstico manda, el puntaje desempata.

    # `confidence` de Overture, tal cual viene. Medido sobre 14.266 lugares de La
    # Plata: siempre poblado, rango 0,0156-0,9994, mediana 0,604. Los otros
    # proveedores (Overpass, Google) no lo tienen y queda en None.
    confianza: Mapped[float | None] = mapped_column(Float, default=None)

    # La fecha más reciente entre las fuentes REALES de Overture. Ojo: `sources`
    # trae siempre dos entradas y la segunda es un artefacto sintético
    # (dataset='Overture', resource='confidence_calculation') que documenta cómo
    # se calculó `confidence` — no es una fuente y se filtra en la consulta.
    fuente_actualizada_en: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    # 0-100. Ver `leadhunter/puntaje.py`: mide calidad de ficha, NO vitalidad.
    # Arranca en 0 y no en NULL para que los leads anteriores a esta columna
    # queden al fondo de su prioridad en vez de arriba (en Postgres los NULL van
    # primeros en un ORDER BY ... DESC).
    puntaje_ficha: Mapped[int] = mapped_column(Integer, default=0, index=True)

    # Columna propia y no una clave dentro de `detalle_diagnostico` porque se usa
    # en el ORDER BY de la cola de auditoría, y ordenar por una clave de JSON hay
    # que escribirlo distinto en SQLite y en Postgres. Ver `auditoria/proceso.py`.
    tiene_instagram: Mapped[bool] = mapped_column(Boolean, default=False, index=True)

    # --- Eje "vitalidad": prueba de que el negocio todavía existe ---
    vitalidad: Mapped[Vitalidad] = mapped_column(
        _enum_col(Vitalidad), default=Vitalidad.DESCONOCIDA, index=True
    )

    # Sucursal de una franquicia o cadena. Es una marca, no un descarte: el lead
    # se queda en la base y se puede filtrar.
    es_cadena: Mapped[bool] = mapped_column(Boolean, default=False, index=True)

    # --- Contacto (permanente) ---
    contacto_id: Mapped[int | None] = mapped_column(ForeignKey("contactos.id"), default=None)
    contacto: Mapped[Contacto | None] = relationship(back_populates="leads")

    # --- Email publicado por el negocio ---
    contacto_email_id: Mapped[int | None] = mapped_column(
        ForeignKey("contactos_email.id"), default=None
    )
    contacto_email: Mapped[ContactoEmail | None] = relationship(back_populates="leads")
    # --- Auditoría del propio pipeline ---
    intentos_auditoria: Mapped[int] = mapped_column(Integer, default=0)
    ultimo_error: Mapped[str | None] = mapped_column(Text, default=None)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)
    actualizado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=ahora, onupdate=ahora
    )

    @property
    def datos_vencidos(self) -> bool:
        """True si hay que refrescar o purgar por la regla de 30 días de Google."""
        if self.fuente is not Fuente.GOOGLE or self.datos_refrescados_en is None:
            return False
        return (ahora() - self.datos_refrescados_en).days >= 30

    def __repr__(self) -> str:
        return f"<Lead {self.id} {self.nombre!r} {self.estado} {self.diagnostico}>"


# Las columnas de `Lead` que salen de la ficha de Google Places, además de las
# de siempre (nombre, dirección, teléfono, sitio). La purga de 30 días las vacía
# y cada barrido las vuelve a escribir. `datos_google` (la respuesta cruda) va
# acá también.
COLUMNAS_FICHA_GOOGLE = (
    "direccion_corta",
    "codigo_postal",
    "localidad",
    "provincia",
    "plus_code",
    "estado_negocio",
    "tipo_principal",
    "tipo_principal_nombre",
    "tipos",
    "sin_local",
    "fecha_apertura",
    "zona_horaria",
    "google_maps_uri",
    "cantidad_fotos",
    "acceso_silla_entrada",
    "acceso_silla_estacionamiento",
    "acceso_silla_banio",
    "acceso_silla_asientos",
    "telefono_nacional",
    "calificacion",
    "cantidad_resenas",
    "nivel_precio",
    "precio_desde",
    "precio_hasta",
    "precio_moneda",
    "horarios",
    "resumen_editorial",
    "resumen_generativo",
    "resumen_resenas",
    "admite_perros",
    "retiro_en_vereda",
    "delivery",
    "consumo_en_local",
    "apto_ninos",
    "apto_grupos",
    "musica_en_vivo",
    "mesas_afuera",
    "acepta_reservas",
    "tiene_banio",
    "para_llevar",
    "sirve_desayuno",
    "sirve_almuerzo",
    "sirve_cena",
    "sirve_brunch",
    "sirve_cafe",
    "sirve_postres",
    "sirve_cerveza",
    "sirve_vino",
    "sirve_cocteles",
    "sirve_vegetariano",
    "menu_infantil",
    "para_ver_deportes",
    "acepta_tarjeta_credito",
    "acepta_tarjeta_debito",
    "solo_efectivo",
    "acepta_pago_nfc",
    "estacionamiento_gratis",
    "estacionamiento_pago",
    "estacionamiento_calle_gratis",
    "estacionamiento_calle_pago",
    "estacionamiento_valet",
    "cochera_gratis",
    "cochera_paga",
    "datos_google",
)


class Resena(Base):
    """Una reseña de Google de un lead (hasta 5 por lugar, las que elige Google).

    Dato del proveedor: caduca a los 30 días con el resto de la ficha.
    """

    __tablename__ = "resenas"

    id: Mapped[int] = mapped_column(primary_key=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    lead: Mapped[Lead] = relationship(back_populates="resenas")

    autor: Mapped[str | None] = mapped_column(Text, default=None)
    calificacion: Mapped[int | None] = mapped_column(Integer, default=None)
    # `text` de Google (puede venir traducido al idioma pedido) y el original.
    texto: Mapped[str | None] = mapped_column(Text, default=None)
    texto_original: Mapped[str | None] = mapped_column(Text, default=None)
    idioma_original: Mapped[str | None] = mapped_column(String(10), default=None)
    publicada_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # "hace un mes", tal como lo escribe Google.
    hace_cuanto: Mapped[str | None] = mapped_column(Text, default=None)

    def __repr__(self) -> str:
        return f"<Resena {self.lead_id} {self.autor!r} {self.calificacion}>"


class MotivoDescarte(StrEnum):
    """Por qué un negocio dejó de ser candidato."""

    WEB_OK = "WEB_OK"  # tiene web y funciona: no hay nada que venderle
    SIN_CONTACTO = "SIN_CONTACTO"  # sin teléfono, email ni perfil verificable
    ERROR = "ERROR"  # falló la auditoría demasiadas veces
    # Ya no se escriben, pero quedan filas viejas en `vistos` con estos motivos y
    # la columna se lee con este enum: sacarlos rompería la lectura de esas filas.
    CADENA = "CADENA"
    NUMERO_YA_USADO = "NUMERO_YA_USADO"
    SIN_WHATSAPP = "SIN_WHATSAPP"
    CERRADO = "CERRADO"
    MANUAL = "MANUAL"


class Visto(Base):
    """Registro liviano de negocios que ya miramos y NO son leads.

    La tabla `leads` queda entonces con leads de verdad y nada más.

    La pregunta natural es por qué guardarlos si no sirven. La respuesta es que
    el `place_id` es lo único que evita volver a procesarlos: sin este registro,
    cada corrida los redescubre, les pega otra vez al sitio para auditarlos y los
    vuelve a descartar. Para siempre, cada vez.

    Por eso se guarda el mínimo indispensable — unos 60 bytes por fila contra los
    ~2KB de un lead completo. Un millón de negocios descartados entran en 60MB.
    """

    __tablename__ = "vistos"
    __table_args__ = (
        UniqueConstraint("fuente", "place_id", name="uq_visto_fuente_place"),
        Index("ix_visto_rubro_ciudad", "rubro", "ciudad"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    fuente: Mapped[Fuente] = mapped_column(_enum_col(Fuente))
    place_id: Mapped[str] = mapped_column(String(255), index=True)
    motivo: Mapped[MotivoDescarte] = mapped_column(_enum_col(MotivoDescarte), index=True)

    # Se conservan sólo para poder medir rendimiento por nicho.
    rubro: Mapped[str] = mapped_column(String(100))
    ciudad: Mapped[str] = mapped_column(String(120))

    visto_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)

    def __repr__(self) -> str:
        return f"<Visto {self.fuente}/{self.place_id} {self.motivo}>"


class Ajuste(Base):
    """Configuración que se cambia en caliente desde el panel.

    Separada del `.env` a propósito: el `.env` son credenciales y decisiones de
    despliegue, esto son perillas de operación (¿el agente está encendido?) que
    tienen que poder cambiarse sin reiniciar y sobrevivir a un reinicio.
    """

    __tablename__ = "ajustes"

    clave: Mapped[str] = mapped_column(String(60), primary_key=True)
    valor: Mapped[str] = mapped_column(String(500))
    actualizado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=ahora, onupdate=ahora
    )

    def __repr__(self) -> str:
        return f"<Ajuste {self.clave}={self.valor}>"


class UsoApi(Base):
    """Contador diario de requests por proveedor.

    Es el cortafuegos contra la factura sorpresa de Google: antes de cada request
    el motor consulta acá y si llegó a la cuota, corta.
    """

    __tablename__ = "uso_api"
    __table_args__ = (UniqueConstraint("fecha", "proveedor", name="uq_uso_fecha_proveedor"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    fecha: Mapped[str] = mapped_column(String(10), index=True)  # YYYY-MM-DD
    proveedor: Mapped[str] = mapped_column(String(30))
    requests: Mapped[int] = mapped_column(Integer, default=0)

    def __repr__(self) -> str:
        return f"<UsoApi {self.fecha} {self.proveedor}={self.requests}>"
