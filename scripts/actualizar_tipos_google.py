"""Refresh leadhunter/prospeccion/tipos_google.py from Google's docs page.

Usage: uv run python scripts/actualizar_tipos_google.py

Downloads the place types page, takes every type listed under "Table A" and
rewrites the snapshot. It sends no Places API request (costs nothing). Then run
the test suite: a rubro whose `tipo_google` Google dropped fails there.
"""

import re
from datetime import date
from pathlib import Path

import httpx

URL = "https://developers.google.com/maps/documentation/places/web-service/place-types"
DESTINO = Path(__file__).resolve().parent.parent / "leadhunter" / "prospeccion" / "tipos_google.py"


def tipos_de_la_tabla_a(html: str) -> list[str]:
    inicio = html.index('id="table-a"')
    fin = html.index('id="table-b"')
    return sorted(set(re.findall(r"<code[^>]*>([a-z0-9_]+)</code>", html[inicio:fin])))


def main() -> None:
    respuesta = httpx.get(URL, follow_redirects=True, timeout=30)
    respuesta.raise_for_status()
    tipos = tipos_de_la_tabla_a(respuesta.text)
    if len(tipos) < 100:
        raise SystemExit(
            f"Only {len(tipos)} types found: the page layout changed, file left as is."
        )
    actual = DESTINO.read_text()
    cabecera = actual[: actual.index("TABLA_A")]
    cabecera = re.sub(
        r"Snapshot taken \S+ \(\d+ types\)",
        f"Snapshot taken {date.today().isoformat()} ({len(tipos)} types)",
        cabecera,
    )
    cuerpo = "\n".join(f'        "{t}",' for t in tipos)
    DESTINO.write_text(
        f"{cabecera}TABLA_A: frozenset[str] = frozenset(\n    {{\n{cuerpo}\n    }}\n)\n"
    )
    print(f"{len(tipos)} types written to {DESTINO.name}")


if __name__ == "__main__":
    main()
