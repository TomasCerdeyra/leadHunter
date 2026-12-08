"""Lo que la consulta a Overture bajaba y tiraba: `confidence` y la fecha de la fuente.

Sin estos dos campos no se puede puntuar nada, y los dos ya venían en el Parquet
que se descarga igual. El único que tiene truco es la fecha: `sources` es una
lista de structs y siempre trae DOS entradas, pero la segunda es un artefacto
sintético de Overture (`dataset='Overture'`, `resource='confidence_calculation'`)
que documenta cómo se calculó `confidence`. Sin filtrarla, la "última
actualización" de todos los lugares sería la de la release y la penalidad por
fuente vieja no encontraría a nadie.

Sin red: la expresión de DuckDB se corre contra una tabla armada a mano con la
misma forma que el Parquet.
"""

from datetime import UTC, datetime

import duckdb
import pytest

from leadhunter.prospeccion.base import Zona
from leadhunter.prospeccion.overture import ProveedorOverture, _a_fecha

ZONA = Zona(nombre="La Plata", lat_min=-35.0, lon_min=-58.1, lat_max=-34.8, lon_max=-57.8)

# Un lugar con la forma real de `sources`: la fuente de verdad y el artefacto.
FILA_SQL = """
SELECT [
    {'dataset': 'meta', 'update_time': '2024-03-01T00:00:00.000Z',
     'resource': 'places', 'record_id': 'abc', 'confidence': 0.62},
    {'dataset': 'Overture', 'update_time': '2026-08-19T00:00:00.000Z',
     'resource': 'confidence_calculation', 'record_id': NULL, 'confidence': NULL}
] AS sources
"""


@pytest.fixture
def proveedor():
    # Release fija: `ultimo_release()` sale a S3 y acá no hay red.
    return ProveedorOverture(release="2026-08-19.0")


def test_la_consulta_pide_la_confianza_y_la_fecha_de_la_fuente(proveedor):
    sql = proveedor._consulta(None, ZONA)
    assert "confidence," in sql
    assert "AS fuente_actualizada" in sql
    # Y sigue filtrando por el umbral, que es lo que corta la basura en el origen.
    assert "confidence >= 0.6" in sql


def test_la_consulta_descarta_el_artefacto_sintetico_de_overture(proveedor):
    """Si esta línea desaparece, todos los lugares quedan fechados en la release."""
    assert "s.dataset != 'Overture'" in proveedor._consulta(None, ZONA)


def test_duckdb_saca_la_fecha_de_la_fuente_real_y_no_la_del_artefacto():
    """La expresión de la consulta, corrida de verdad contra la forma del Parquet."""
    con = duckdb.connect()
    con.execute("SET enable_progress_bar=false;")
    (fecha,) = con.execute(
        f"""
        SELECT list_max(
            list_transform(
                list_filter(sources, s -> s.dataset != 'Overture'),
                s -> s.update_time
            )
        ) FROM ({FILA_SQL})
        """
    ).fetchone()
    con.close()

    assert fecha.startswith("2024-03-01"), "se coló el artefacto de confidence_calculation"


def test_el_negocio_crudo_se_lleva_las_dos_senales(proveedor):
    """El viaje entero: la fila del Parquet hasta el `NegocioCrudo` que ve el motor."""
    fila = (
        "08f2e5d1",  # id
        "Panadería La Esquina",  # nombre
        "Calle 12 890",  # direccion
        -57.95,  # lon
        -34.92,  # lat
        ["+542211234567"],  # phones
        ["hola@laesquina.com.ar"],  # emails
        ["https://laesquina.com.ar"],  # websites
        ["https://instagram.com/laesquina"],  # socials
        "bakery",  # categoria
        0.7314,  # confidence
        "2024-03-01T00:00:00.000Z",  # fuente_actualizada
    )
    n = proveedor._parsear(fila)

    assert n.confianza == 0.7314
    assert n.fuente_actualizada_en == datetime(2024, 3, 1, tzinfo=UTC)
    assert n.redes["instagram"] == "https://instagram.com/laesquina"


@pytest.mark.parametrize(
    "crudo,esperado",
    [
        ("2024-03-01T00:00:00.000Z", datetime(2024, 3, 1, tzinfo=UTC)),
        ("2024-03-01T00:00:00+00:00", datetime(2024, 3, 1, tzinfo=UTC)),
        # DuckDB puede devolverlo ya tipado como TIMESTAMP, sin zona.
        (datetime(2024, 3, 1), datetime(2024, 3, 1, tzinfo=UTC)),
        (None, None),
        # Basura: se ignora en vez de romper la corrida entera de prospección.
        ("cuando quieras", None),
    ],
)
def test_la_fecha_de_la_fuente_se_normaliza_a_utc(crudo, esperado):
    assert _a_fecha(crudo) == esperado


def test_un_proveedor_sin_estas_senales_las_deja_en_none():
    """Overpass y Google no publican nada equivalente; el puntaje lo tolera."""
    from leadhunter.prospeccion.base import NegocioCrudo

    n = NegocioCrudo(place_id="p1", nombre="Kiosco", telefono="+542211234567")
    assert n.confianza is None
    assert n.fuente_actualizada_en is None
