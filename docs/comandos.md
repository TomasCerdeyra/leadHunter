# Comandos

Casi todo se hace desde el panel. La terminal sirve para lo mismo y para algunas cosas más.

Todos se corren con `uv run leadhunter <comando>`. Para ver las opciones de cada uno: `uv run leadhunter <comando> --help`.

## Lo de todos los días

| Comando | Para qué |
|---|---|
| `servicio` | Arranca el panel y el proceso que revisa los negocios nuevos. Queda corriendo |
| `panel` | Solo el panel (si el servicio ya está corriendo, abre el navegador) |
| `leads` | Lista los prospectos guardados, los mejores primero |
| `ver <id>` | La ficha completa de un negocio |
| `estado` | Cuántos negocios hay en cada etapa |

## Buscar y revisar

| Comando | Para qué |
|---|---|
| `prospectar` | Busca un rubro en una ciudad (`--dry-run` para probar sin guardar) |
| `auditar` | Revisa las webs de los negocios que faltan |
| `ciclo` | Una sola vuelta de revisión |
| `rubros` | Los rubros que se pueden buscar |
| `objetivos` | Las ciudades barridas y cuánto falta de cada una |

## Analizar

| Comando | Para qué |
|---|---|
| `informe` | Qué porcentaje de cada rubro no tiene web en una ciudad |
| `censo` | Los negocios de una ciudad ordenados por dirección, para recorrerla a pie |
| `rendimiento` | Qué rubro da más prospectos por negocio encontrado |
| `exportar` | Exporta a CSV o JSON. Solo exporta datos de Overture Maps: los de Google no se pueden redistribuir (ver [aviso legal](aviso-legal.md)) |

## Mantenimiento

| Comando | Para qué |
|---|---|
| `config` | Muestra la configuración activa, sin mostrar las claves |
| `salud` | Cuánto ocupa la base y cuánto espacio queda |
| `purgar` | Borra los datos de Google de más de 30 días y compacta los descartados (`--dry-run` para contar sin borrar) |
| `rediagnosticar` | Recalcula los `SOLO_REDES` si cambia el criterio (`--aplicar` para guardar) |
| `rediagnosticar-web-vieja` | Busca webs viejas entre las que estaban OK (`--aplicar` para guardar) |
| `reauditar-webs` | Vuelve a revisar las webs de los negocios guardados con el criterio actual (`--aplicar` para guardar; apagá el agente antes) |
| `ubicar-ciudades` | Ubica las ciudades del catálogo en el mapa, para sugerirlas por cercanía |
| `comparar` | Compara qué fuente de datos trae más negocios con contacto |

`purgar` y `rediagnosticar-web-vieja` también tienen su botón en el panel, en **Mantenimiento** (el engranaje ⚙), con un modo de prueba que no toca nada.

## Para desarrollar

```bash
uv run pytest          # corre los tests (no usan internet)
```
