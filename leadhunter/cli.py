"""CLI de LeadHunter. Cada fase del pipeline es un comando que se puede correr suelto."""

import asyncio
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from .config import get_config

app = typer.Typer(
    help="LeadHunter — arma una base de prospectos: negocios sin web o con web deficiente, con sus datos de contacto.",
    no_args_is_help=True,
)
consola = Console()


@app.callback()
def _main() -> None:
    """Sin esto Typer colapsa la app en un solo comando cuando hay uno solo."""


@app.command()
def config() -> None:
    """Muestra la configuración activa (sin exponer secretos)."""
    c = get_config()
    t = Table(title="Configuración de LeadHunter")
    t.add_column("Opción", style="cyan")
    t.add_column("Valor")

    def secreto(v: str) -> str:
        return f"[green]cargado ({len(v)} chars)[/]" if v else "[yellow]vacío[/]"

    t.add_row("proveedor", str(c.proveedor))
    t.add_row("país", c.pais)
    t.add_row("base de datos", c.database_url.split("@")[-1])
    t.add_row("google api key", secreto(c.google_maps_api_key))
    t.add_row("cuota diaria google", str(c.google_cuota_diaria))
    t.add_row("cuota mensual google", str(c.google_cuota_mensual))
    t.add_row("retención datos google (días)", str(c.dias_retencion_datos_google))
    consola.print(t)


@app.command()
def rubros() -> None:
    """Lista los rubros que se pueden prospectar."""
    from .prospeccion.rubros import RUBROS

    t = Table(title="Rubros disponibles")
    t.add_column("Clave", style="cyan")
    t.add_column("Rubro")
    t.add_column("Etiquetas OSM", style="dim")
    t.add_column("Tipo Google", style="dim")
    for r in RUBROS.values():
        t.add_row(
            r.clave,
            r.etiqueta,
            ", ".join(f"{k}={v}" for k, v in r.tags_osm),
            r.tipo_google or "—",
        )
    consola.print(t)


@app.command()
def prospectar(
    rubro: Annotated[str, typer.Argument(help="Clave del rubro (ver: leadhunter rubros)")],
    ciudad: Annotated[str, typer.Argument(help="Ciudad o localidad")],
    proveedor: Annotated[
        str | None, typer.Option(help="overpass o google. Por defecto, el del .env")
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Busca y muestra, pero no guarda nada")
    ] = False,
) -> None:
    """Busca negocios de un rubro en una ciudad y los guarda como leads nuevos."""
    from .prospeccion.motor import crear_proveedor
    from .prospeccion.motor import prospectar as _prospectar

    async def correr():
        prov = crear_proveedor(proveedor) if proveedor else None
        try:
            return await _prospectar(rubro, ciudad, proveedor=prov, dry_run=dry_run)
        finally:
            if prov:
                await prov.cerrar()

    resultado = asyncio.run(correr())
    consola.print(f"\n[bold green]{resultado}[/]")


@app.command()
def comparar(
    rubro: Annotated[str, typer.Argument(help="Clave del rubro")],
    ciudad: Annotated[str, typer.Argument(help="Ciudad o localidad")],
    presupuesto: Annotated[
        int, typer.Option(help="Tope de requests a Google para esta prueba")
    ] = 12,
) -> None:
    """Mide cuál proveedor te da más negocios CONTACTABLES. Gasta pocas requests."""
    from .comparador import comparar as _comparar

    coberturas = asyncio.run(_comparar(rubro, ciudad, get_config().pais, presupuesto))

    t = Table(title=f"{rubro} en {ciudad} — cobertura por proveedor")
    t.add_column("Proveedor", style="cyan")
    t.add_column("Negocios", justify="right")
    t.add_column("Con tel.", justify="right")
    t.add_column("Celulares", justify="right")
    t.add_column("Con web", justify="right")
    t.add_column("CONTACTABLES", justify="right", style="bold green")
    t.add_column("Requests", justify="right", style="dim")

    for c in coberturas:
        if c.error:
            t.add_row(c.proveedor, f"[red]{c.error}[/]", "", "", "", "", "")
            continue
        t.add_row(
            c.proveedor,
            str(c.total),
            str(c.con_telefono),
            f"{c.con_movil} ({c.porcentaje_movil:.0f}%)",
            str(c.con_web),
            f"{c.contactables} ({c.porcentaje_contactable:.0f}%)",
            str(c.requests or "—"),
        )
    consola.print(t)

    validos = sorted((c for c in coberturas if not c.error), key=lambda c: -c.contactables)
    if len(validos) >= 2:
        mejor, resto = validos[0], validos[1:]
        detalle = ", ".join(f"{c.contactables} de {c.proveedor}" for c in resto)
        consola.print(
            f"\n[bold]Lo único que importa:[/] [bold green]{mejor.proveedor}[/] te da "
            f"[bold green]{mejor.contactables}[/] negocios contactables, contra {detalle}."
        )
    else:
        consola.print("\n[yellow]Ningún proveedor devolvió datos comparables.[/]")


@app.command()
def auditar(
    limite: Annotated[int, typer.Option(help="Cuántos leads auditar en esta corrida")] = 50,
    concurrencia: Annotated[int, typer.Option(help="Sitios en paralelo")] = 8,
) -> None:
    """Audita los leads pendientes: revisa su web y les busca teléfono, email y redes."""
    from .auditoria.proceso import auditar_pendientes

    resumen = asyncio.run(auditar_pendientes(limite=limite, concurrencia=concurrencia))
    consola.print(f"\n[bold green]{resumen}[/]")


@app.command()
def rediagnosticar(
    aplicar: Annotated[
        bool, typer.Option("--aplicar", help="Escribir los cambios (sin esto sólo informa)")
    ] = False,
) -> None:
    """Recalcula los SOLO_REDES con el criterio de perfil verificable.

    Hasta ahora bastaba con que el proveedor trajera cualquier red. Overture
    arrastra un `facebook.com/<id numérico>` para casi cualquier local fichado,
    así que casi todo el embudo terminó en el mejor diagnóstico sobre una página
    que nadie miró. Los que no tienen un perfil de verdad pasan a SIN_WEB.
    """
    from .reparar import rediagnosticar_solo_redes

    resumen = rediagnosticar_solo_redes(dry_run=not aplicar)
    consola.print(f"\n[bold green]{resumen}[/]")
    if not aplicar:
        consola.print(
            "\n[yellow]Esto fue una simulación: no se tocó nada.[/]\n"
            "Para aplicarlo: [bold]uv run leadhunter rediagnosticar --aplicar[/]"
        )


@app.command()
def reauditar_webs(
    aplicar: Annotated[
        bool, typer.Option("--aplicar", help="Escribir los cambios (sin esto sólo informa)")
    ] = False,
    concurrencia: Annotated[int, typer.Option(help="Sitios en paralelo")] = 8,
) -> None:
    """Vuelve a revisar las webs de los negocios guardados con el criterio actual.

    Sirve cuando cambia cómo se diagnostica una web. Cada negocio con web pasa
    otra vez por la auditoría completa, así que el que ahora resulta vendible
    queda con su contacto. Apagá el agente antes: audita la misma cola.
    """
    from .reparar import reauditar_webs as reauditar

    resumen = asyncio.run(reauditar(dry_run=not aplicar, concurrencia=concurrencia))
    consola.print(f"\n[bold green]{resumen}[/]")
    if not aplicar:
        consola.print(
            "\n[yellow]Esto fue una simulación: no se tocó nada.[/]\n"
            "Para aplicarlo: [bold]uv run leadhunter reauditar-webs --aplicar[/]"
        )


@app.command()
def rediagnosticar_web_vieja(
    aplicar: Annotated[
        bool, typer.Option("--aplicar", help="Escribir los cambios (sin esto sólo informa)")
    ] = False,
    limite: Annotated[int, typer.Option(help="Cuántos sitios revisar como máximo (0 = todos)")] = 0,
    concurrencia: Annotated[int, typer.Option(help="Sitios en paralelo")] = 6,
) -> None:
    """Busca webs viejas entre los WEB_OK que ya están guardados.

    El diagnóstico era binario y sólo miraba problemas técnicos: una web de 2011
    con HTTPS válido y que carga rápido salía WEB_OK y quedaba fuera de todo.
    Ese es justamente el cliente del producto de remodelación, y encima es el
    único segmento con vida probada — el servidor contestó, alguien paga el
    hosting.

    Ojo: esto vuelve a bajar el HTML de cada sitio, porque las señales de
    antigüedad no se guardaron nunca. Tarda y usa red. Se puede cortar con
    Ctrl-C: lo que ya cambió queda grabado y la próxima corrida sigue desde ahí.

    Lo que encuentra sigue en NO_VENDIBLE: es el mercado de remodelación, no
    el de hacer una web de cero. Se consulta con `leads --diagnostico WEB_VIEJA`.
    """
    from .reparar import rediagnosticar_web_vieja as revisar

    resumen = asyncio.run(
        revisar(dry_run=not aplicar, limite=limite or None, concurrencia=concurrencia)
    )
    consola.print(f"\n[bold green]{resumen}[/]")
    if not aplicar:
        consola.print(
            "\n[yellow]Esto fue una simulación: no se tocó nada.[/]\n"
            "Para aplicarlo: [bold]uv run leadhunter rediagnosticar-web-vieja --aplicar[/]"
        )


@app.command()
def ver(lead_id: Annotated[int, typer.Argument(help="ID del lead")]) -> None:
    """Muestra la ficha completa de un lead."""
    from .auditoria.auditor import resumir_problemas
    from .db import sesion
    from .models import Lead

    with sesion() as s:
        l = s.get(Lead, lead_id)
        if l is None:
            consola.print(f"[red]No existe el lead {lead_id}[/]")
            raise typer.Exit(1)

        consola.print(f"\n[bold cyan]{l.nombre}[/]  ({l.rubro}, {l.ciudad})")
        consola.print(f"  estado      : {l.estado}")
        consola.print(f"  diagnóstico : {l.diagnostico}  (prioridad {l.prioridad})")
        consola.print(f"  web         : {l.sitio_web or '—'}")
        if l.contacto:
            tipo = "celular" if l.contacto.es_movil else "línea fija"
            consola.print(f"  teléfono    : {l.contacto.telefono_e164} ({tipo})")
            consola.print(f"  link        : {l.contacto.link_whatsapp_base}")
        if l.contacto_email:
            consola.print(f"  email       : {l.contacto_email.email}")
        verificadas = (l.detalle_diagnostico or {}).get("redes_verificadas") or {}
        for red, url in verificadas.items():
            consola.print(f"  {red:<12}: {url}")
        consola.print(f"  vitalidad   : {l.vitalidad}")
        if l.es_cadena:
            consola.print("  [yellow]sucursal de una cadena o franquicia[/]")
        for p in resumir_problemas(l.detalle_diagnostico or {}):
            consola.print(f"    · {p}")
        if l.ultimo_error:
            consola.print(f"  [yellow]advertencias: {l.ultimo_error}[/]")


@app.command()
def leads(
    estado: Annotated[str | None, typer.Option(help="Filtrar por estado")] = None,
    # Es lo único que hace consultable al segmento WEB_VIEJA desde la terminal:
    # no está en ninguna cola, así que sin este filtro habría que ir al panel o
    # escribir SQL para saber cuántos hay.
    diagnostico: Annotated[str | None, typer.Option(help="Filtrar por diagnóstico")] = None,
    limite: Annotated[int, typer.Option()] = 20,
) -> None:
    """Lista los leads guardados, mejores primero."""
    from sqlalchemy import select

    from .db import sesion
    from .models import Lead

    with sesion() as s:
        q = (
            select(Lead)
            .order_by(Lead.prioridad, Lead.puntaje_ficha.desc(), Lead.creado_en.desc())
            .limit(limite)
        )
        if estado:
            q = q.where(Lead.estado == estado.upper())
        if diagnostico:
            q = q.where(Lead.diagnostico == diagnostico.upper())
        filas = list(s.scalars(q))

        t = Table(title=f"Leads ({len(filas)})")
        t.add_column("#", style="dim")
        t.add_column("Negocio")
        t.add_column("Rubro", style="dim")
        t.add_column("Estado", style="cyan")
        t.add_column("Diagnóstico", style="magenta")
        t.add_column("Teléfono")
        t.add_column("Pri", style="dim")
        for l in filas:
            tel = l.contacto.telefono_e164 if l.contacto else "—"
            if l.contacto and not l.contacto.es_movil:
                tel += " (fija)"
            t.add_row(
                str(l.id),
                (l.nombre or "?")[:34],
                l.rubro,
                str(l.estado),
                str(l.diagnostico or "—"),
                tel,
                str(l.prioridad),
            )
        consola.print(t)


@app.command()
def ciclo(
    auditoria: Annotated[int, typer.Option(help="Tope de leads a auditar")] = 60,
) -> None:
    """Corre una vuelta de auditoría. Buscar negocios se larga desde el panel (Barrido)."""
    from .orquestador import ciclo_completo

    resultado = asyncio.run(ciclo_completo(auditoria))
    color = "red" if resultado.error else "green"
    consola.print(f"\n[bold {color}]{resultado}[/]")


@app.command()
def servicio() -> None:
    """Arranca el servicio: el bucle de trabajo + el panel. Queda corriendo."""
    from . import db
    from .orquestador import Servicio

    db.preparar_base()
    Servicio().correr()


@app.command()
def purgar(
    dias_gracia: Annotated[
        int, typer.Option(help="Días antes de compactar un lead descartado")
    ] = 7,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Cuenta lo que borraría, no borra nada")
    ] = False,
) -> None:
    """Libera espacio: purga datos de Google vencidos y compacta los descartados.

    La purga vacía, pasados los 30 días, todo lo que vino de Google (nombre,
    dirección, teléfono, web, la ficha completa y sus reseñas) y conserva el
    place_id.

    No corre solo: es manual a propósito (o desde la acción del panel).
    """
    from .retencion import compactar_descartados, purgar_datos_vencidos

    n = purgar_datos_vencidos(dry_run=dry_run)
    m = compactar_descartados(dias_gracia, dry_run=dry_run)
    verbo = "se purgarían" if dry_run else "purgados"
    consola.print(f"[green]{n} leads {verbo} por retención de Google[/]")
    consola.print(
        f"[green]{m} descartados {'se compactarían' if dry_run else 'compactados'}[/] "
        "[dim](se conserva el place_id para no volver a procesarlos)[/]"
    )
    if dry_run:
        consola.print("\n[yellow]Esto fue una simulación: no se tocó nada.[/]")


@app.command()
def rendimiento(
    minimo: Annotated[int, typer.Option(help="Mínimo de negocios para tomarlo en serio")] = 10,
) -> None:
    """Qué nicho rinde mejor: tasa de leads sobre negocios encontrados."""
    from .rendimiento import sugerir_objetivos, tablero

    filas = tablero(minimo)
    if not filas:
        consola.print("[yellow]Todavía no hay corridas suficientes para medir.[/]")
        return

    t = Table(title="Rendimiento por nicho (mejor primero)")
    t.add_column("Rubro", style="cyan")
    t.add_column("Ciudad")
    t.add_column("Encontrados", justify="right")
    t.add_column("Leads", justify="right", style="bold green")
    t.add_column("Tasa", justify="right", style="bold")
    t.add_column("Sin web / solo redes", justify="right", style="magenta")
    for r in filas:
        t.add_row(
            r.rubro,
            r.ciudad[:24],
            str(r.encontrados),
            str(r.vendibles),
            f"{r.tasa:.0f}%",
            f"{r.solo_redes + r.sin_web} ({r.calidad:.0f}%)",
        )
    consola.print(t)

    if sugerencias := sugerir_objetivos():
        consola.print("\n[bold]Rubros que vienen rindiendo:[/]")
        for rubro, ciudad, motivo in sugerencias:
            consola.print(f"  [cyan]{rubro}[/] [dim](p. ej. en {ciudad}) — {motivo}[/]")


@app.command()
def censo(
    ciudad: Annotated[str, typer.Argument(help="Ciudad, como figura en los objetivos")],
    calle: Annotated[str, typer.Option(help="Filtrar por un pedazo de la dirección")] = "",
    csv: Annotated[str, typer.Option(help="Guardar en este archivo en vez de mostrarlo")] = "",
) -> None:
    """Lo que la base tiene de una ciudad, ordenado por dirección, para salir a caminar.

    Sirve para medir el agujero de cobertura, que es la única pregunta que no se
    puede contestar mirando los datos: cuántos negocios REALES no están en
    Overture. Un negocio que no está en ningún dataset es invisible para todos
    los datasets, así que compararlos entre sí no lo detecta — hay que ir a
    mirar.

    El método: elegís una avenida comercial, imprimís esto o te lo llevás en el
    celular, caminás cinco cuadras anotando cada local que ves, y después contás
    cuántos de los que anotaste no estaban en la lista. Ese porcentaje es el
    agujero.

    Incluye los NO_VENDIBLE a propósito: para medir cobertura importa si el
    negocio ESTÁ en la base, no si se le puede vender algo.
    """
    from sqlalchemy import select

    from .db import sesion
    from .models import Lead

    with sesion() as s:
        q = select(Lead).where(Lead.ciudad == ciudad)
        if calle:
            q = q.where(Lead.direccion.ilike(f"%{calle}%"))
        filas = list(s.scalars(q.order_by(Lead.direccion, Lead.nombre)))

    if not filas:
        consola.print(f"[yellow]No hay nada en la base para {ciudad!r}[/]")
        raise typer.Exit(1)

    if csv:
        import csv as csv_mod

        with open(csv, "w", newline="", encoding="utf-8") as f:
            w = csv_mod.writer(f)
            w.writerow(["nombre", "direccion", "rubro", "diagnostico", "estado", "telefono"])
            for l in filas:
                w.writerow(
                    [
                        l.nombre or "",
                        l.direccion or "",
                        l.rubro,
                        l.diagnostico or "",
                        l.estado,
                        l.telefono_original or "",
                    ]
                )
        consola.print(f"[green]{len(filas)} negocios escritos en {csv}[/]")
        return

    t = Table(title=f"Censo de {ciudad}" + (f" — calle {calle!r}" if calle else ""))
    t.add_column("Nombre", style="cyan")
    t.add_column("Dirección")
    t.add_column("Rubro", style="dim")
    t.add_column("Diagnóstico", style="magenta")
    for l in filas:
        t.add_row(
            (l.nombre or "—")[:38],
            (l.direccion or "—")[:44],
            l.rubro[:18],
            str(l.diagnostico or "sin auditar"),
        )
    consola.print(t)
    consola.print(
        f"\n[dim]{len(filas)} negocios. Los que veas caminando y no estén acá "
        f"son el agujero de cobertura.[/]"
    )


@app.command()
def exportar(
    salida: Annotated[str, typer.Option(help="Archivo de salida. Sin esto, uno con fecha")] = "",
    formato: Annotated[str, typer.Option(help="csv o json")] = "csv",
    rubro: Annotated[str, typer.Option(help="Clave del rubro (ver: leadhunter rubros)")] = "",
    ciudad: Annotated[str, typer.Option(help="Ciudad; alcanza con el principio del nombre")] = "",
    diagnostico: Annotated[str, typer.Option(help="SIN_WEB, SOLO_REDES, WEB_VIEJA...")] = "",
    puntaje: Annotated[int, typer.Option(help="Puntaje de ficha mínimo (0-100)")] = 0,
    aviso_legal: Annotated[
        bool, typer.Option("--aviso-legal", help="Vuelve a mostrar el aviso de la Ley 25.326")
    ] = False,
) -> None:
    """Exporta el dataset filtrado a CSV o JSON.

    Sólo salen datos de Overture, y no es configurable: Overpass es ODbL
    share-alike (re-empaquetarlo obliga a liberar la base combinada) y los ToS de
    Google prohíben usar su contenido para "a listings or directory service".
    Ver `leadhunter/exportacion.py`.
    """
    from .exportacion import (
        AVISO_LEGAL,
        aviso_legal_pendiente,
        marcar_aviso_legal_visto,
    )
    from .exportacion import (
        exportar as _exportar,
    )
    from .models import Diagnostico

    if aviso_legal:
        consola.print(f"\n[yellow]{AVISO_LEGAL}[/]\n")
        return

    if formato not in ("csv", "json"):
        consola.print(f"[red]Formato {formato!r} desconocido. Son csv o json.[/]")
        raise typer.Exit(1)

    diag = None
    if diagnostico:
        try:
            diag = Diagnostico(diagnostico.upper())
        except ValueError:
            validos = ", ".join(d.value for d in Diagnostico)
            consola.print(f"[red]Diagnóstico {diagnostico!r} desconocido. Son: {validos}[/]")
            raise typer.Exit(1) from None

    destino = salida or _nombre_de_archivo("leads", ciudad or rubro, formato)

    resultado = _exportar(
        destino,
        formato=formato,
        rubro=rubro or None,
        ciudad=ciudad or None,
        diagnostico=diag,
        puntaje_minimo=puntaje,
    )

    if resultado.cantidad == 0:
        consola.print("[yellow]Ningún lead de Overture pasa esos filtros.[/]")

    # Antes del resumen y no después: si va al final queda tapado por el
    # "escrito en tal archivo", que es lo que uno mira.
    if aviso_legal_pendiente():
        consola.print(f"\n[yellow]{AVISO_LEGAL}[/]\n")
        marcar_aviso_legal_visto()

    consola.print(f"[green]{resultado.cantidad} negocios escritos en {resultado.archivo}[/]")
    if resultado.archivo_atribucion:
        consola.print(
            f"[dim]Atribución de Overture en {resultado.archivo_atribucion} — "
            f"tiene que viajar con el CSV.[/]"
        )
    else:
        consola.print("[dim]La atribución de Overture va en la cabecera del JSON.[/]")


@app.command()
def informe(
    ciudad: Annotated[str, typer.Argument(help="Ciudad; alcanza con el principio del nombre")],
    minimo: Annotated[int, typer.Option(help="Mínimo de negocios para mostrar el rubro")] = 3,
    salida: Annotated[str, typer.Option(help="Guardar también en este archivo")] = "",
    formato: Annotated[str, typer.Option(help="csv o json, para --salida")] = "csv",
) -> None:
    """La brecha digital de una ciudad, por rubro. Es la mejor herramienta de venta.

    Llegar diciendo "el 84 % de los almacenes de tu ciudad no tiene web, lo medí"
    vale más que cualquier discurso de venta. Son agregados, no filas: por
    eso acá sí entran todas las fuentes (ver el comentario del informe en
    `exportacion.py`).
    """
    from .exportacion import exportar_informe, informe_ciudad

    inf = informe_ciudad(ciudad, minimo=minimo)
    if inf.total.negocios == 0:
        consola.print(f"[yellow]No hay nada en la base para {ciudad!r}[/]")
        raise typer.Exit(1)

    t = Table(title=f"Brecha digital de {ciudad} — {inf.total.negocios} negocios relevados")
    t.add_column("Rubro", style="cyan")
    t.add_column("Negocios", justify="right")
    t.add_column("Auditados", justify="right", style="dim")
    t.add_column("Sin web propia", justify="right", style="bold green")
    t.add_column("%", justify="right", style="bold")
    t.add_column("Sólo redes", justify="right", style="magenta")
    t.add_column("Web vieja", justify="right", style="yellow")
    t.add_column("Web OK", justify="right", style="dim")

    def pct(v: float | None) -> str:
        # "—" y no "0 %" cuando no hay nada auditado: ver BrechaRubro._pct.
        return "—" if v is None else f"{v:.0f}%"

    for f in [*inf.filas, inf.total]:
        t.add_row(
            f.rubro,
            str(f.negocios),
            str(f.auditados),
            str(f.sin_web_propia),
            pct(f.pct_sin_web_propia),
            str(f.solo_redes),
            str(f.web_vieja),
            str(f.web_ok),
            style="bold" if f is inf.total else None,
        )
    consola.print(t)

    if inf.total.sin_auditar:
        consola.print(
            f"[dim]{inf.total.sin_auditar} negocios todavía sin auditar: no entran en "
            f"los porcentajes. Corré `leadhunter auditar` para cerrarlos.[/]"
        )
    consola.print(f"[dim]{inf.nota_de_fuentes}[/]")

    if salida:
        archivo = exportar_informe(inf, salida, formato=formato)
        consola.print(f"[green]Informe escrito en {archivo}[/]")


def _nombre_de_archivo(prefijo: str, detalle: str, formato: str) -> str:
    """Un nombre de archivo previsible cuando no se pasa --salida.

    Con fecha porque estos archivos se mandan por mail y terminan conviviendo:
    "leads.csv" y "leads (1).csv" no se distinguen a los tres días.
    """
    from datetime import date

    partes = [prefijo]
    if detalle:
        # La ciudad viene como "Baradero, Buenos Aires": todo lo que no sea
        # letra o número pasa a guión y se corta en el primer tramo útil.
        limpio = "".join(c if c.isalnum() else "-" for c in detalle.lower())
        partes.append("-".join(p for p in limpio.split("-") if p)[:40])
    partes.append(date.today().isoformat())
    return "-".join(partes) + f".{formato}"


@app.command()
def objetivos() -> None:
    """Lista las ciudades barridas y hasta dónde llegó cada una."""
    from .objetivos import cargar
    from .prospeccion.rubros import RUBROS

    t = Table(title="Ciudades barridas (objetivos.json)")
    t.add_column("Ciudad", style="cyan")
    t.add_column("Rubros completos", justify="right")
    t.add_column("A medias")
    t.add_column("Último barrido", style="dim")
    t.add_column("Leads", justify="right")
    for o in cargar():
        a_medias = ", ".join(
            f"{r} (celda {c + 1}/{o.celdas or '?'})" for r, c in o.en_curso.items()
        )
        t.add_row(
            o.ciudad,
            f"{len(o.rubros_completos)}/{len(RUBROS)}",
            a_medias or "—",
            o.ultima_corrida or "nunca",
            str(o.leads_totales),
        )
    consola.print(t)


@app.command()
def panel(
    puerto: Annotated[int | None, typer.Option(help="Puerto del panel")] = None,
    abrir: Annotated[bool, typer.Option("--abrir", help="Abre el navegador solo")] = True,
) -> None:
    """Levanta el panel web. Si el servicio ya está corriendo, sólo abre el navegador."""
    import socket
    import webbrowser

    import uvicorn

    from .web import crear_app

    c = get_config()
    host, port = c.panel_host, puerto or c.panel_puerto
    url = f"http://{host}:{port}"

    # Si `servicio` ya está corriendo, el panel ya está levantado y este comando
    # sólo chocaría con "address already in use". Mejor abrir el navegador y listo.
    with socket.socket() as sock:
        ocupado = sock.connect_ex((host, port)) == 0

    if ocupado:
        consola.print(f"[green]El panel ya está corriendo en[/] [bold cyan]{url}[/]")
        consola.print("[dim]Lo levantó `leadhunter servicio`. Abriendo el navegador…[/]")
        webbrowser.open(url)
        return

    from . import db

    db.preparar_base()
    consola.print(f"[bold green]Panel en[/] [bold cyan]{url}[/]   [dim](Ctrl+C para cortar)[/]")
    if abrir:
        # Se abre en un hilo aparte porque uvicorn.run bloquea acá abajo.
        import threading

        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(crear_app(), host=host, port=port, log_level="warning")


@app.command()
def salud() -> None:
    """Cuánto pesa la base y cuánto margen queda en el plan free de Supabase."""
    from sqlalchemy import text

    from .db import sesion
    from .models import Lead, Visto

    LIMITE_MB = 500  # plan free de Supabase

    with sesion() as s:
        filas = s.execute(
            text(
                """SELECT relname, pg_total_relation_size(c.oid) AS bytes,
                          pg_size_pretty(pg_total_relation_size(c.oid)) AS lindo
                   FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                   WHERE n.nspname = 'public' AND relkind = 'r'
                   ORDER BY bytes DESC"""
            )
        ).all()
        total_mb = s.execute(
            text("SELECT pg_database_size(current_database()) / 1048576.0")
        ).scalar()
        n_leads = s.query(Lead).count()
        n_vistos = s.query(Visto).count()

    t = Table(title="Salud de la base")
    t.add_column("Tabla", style="cyan")
    t.add_column("Tamaño", justify="right")
    t.add_column("Filas", justify="right", style="dim")
    conteos = {"leads": n_leads, "vistos": n_vistos}
    for nombre, _b, lindo in filas:
        t.add_row(nombre, lindo, str(conteos.get(nombre, "")))
    consola.print(t)

    pct = total_mb / LIMITE_MB * 100
    color = "red" if pct > 80 else "yellow" if pct > 50 else "green"
    consola.print(f"\n[{color}]{total_mb:.0f} MB de {LIMITE_MB} MB ({pct:.0f}% del plan free)[/]")

    procesados = n_leads + n_vistos
    if procesados > 0 and total_mb > 0:
        # Se descuenta el piso de ~10MB que ocupa Postgres vacío, si no la
        # proyección sale disparatada con pocos datos.
        mb_utiles = max(total_mb - 10, 0.1)
        por_negocio = mb_utiles / procesados
        capacidad = int((LIMITE_MB - 10) / por_negocio) if por_negocio else 0
        consola.print(
            f"[dim]{procesados} negocios procesados. A este ritmo entran "
            f"~{capacidad:,} antes de llegar al límite.[/]".replace(",", ".")
        )


@app.command()
def estado() -> None:
    """Resumen del embudo: cuántos leads hay en cada etapa."""
    from sqlalchemy import func, select

    from .db import sesion
    from .models import Lead

    with sesion() as s:
        por_estado = s.execute(select(Lead.estado, func.count()).group_by(Lead.estado)).all()
        por_diag = s.execute(
            select(Lead.diagnostico, func.count())
            .where(Lead.diagnostico.is_not(None))
            .group_by(Lead.diagnostico)
        ).all()

    t = Table(title="Embudo")
    t.add_column("Etapa", style="cyan")
    t.add_column("Leads", justify="right")
    for est, n in sorted(por_estado, key=lambda x: -x[1]):
        t.add_row(str(est), str(n))
    consola.print(t)

    if por_diag:
        t2 = Table(title="Diagnósticos")
        t2.add_column("Hallazgo", style="magenta")
        t2.add_column("Leads", justify="right")
        for d, n in sorted(por_diag, key=lambda x: -x[1]):
            t2.add_row(str(d), str(n))
        consola.print(t2)


if __name__ == "__main__":
    app()


@app.command()
def ubicar_ciudades() -> None:
    """Geocodifica el catálogo de ciudades para ordenar las sugerencias por cercanía.

    Se corre una sola vez: las coordenadas quedan en `ciudades_coords.json`.
    """
    from .ciudades import CIUDADES, completar_coordenadas

    nuevas = asyncio.run(completar_coordenadas())
    consola.print(f"\n[bold green]{nuevas} ciudades nuevas ubicadas[/] de {len(CIUDADES)} en total")
