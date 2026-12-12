"""The zone sweep as it goes, for the panel's live map (S4 of odd/tasks/mapa.md).

The Google provider publishes here, before each request, the cell it is about to
search, the cells already searched and the ones still pending; the panel reads it
when it polls `/api/barrido/estado`. One sweep runs at a time per process (the
panel's `BARRIDO` lock), so a single snapshot is enough. Each publish replaces
the whole snapshot, so a reader never sees half of one.
"""

Celda = list[float]  # south, west, north, east

_estado: dict | None = None


def publicar(
    ciudad: str,
    caja: Celda,
    actual: Celda | None,
    hechas: list[Celda],
    pendientes: list[Celda],
) -> None:
    global _estado
    _estado = {
        "ciudad": ciudad,
        "caja": caja,
        "actual": actual,
        "hechas": list(hechas),
        "pendientes": list(pendientes),
    }


def estado() -> dict | None:
    """The last snapshot; None when no zone sweep ran in this process."""
    return _estado


def limpiar() -> None:
    global _estado
    _estado = None
