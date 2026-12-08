# Cómo barrer una ciudad con Google: lo que se probó y lo que funcionó

Mediciones hechas en San Pedro (Buenos Aires) el 2 de diciembre de 2026, con
pedidos reales a la Places API (New). El barrido por zona que usa LeadHunter
sale de acá.

## La conclusión, en corto

**Barrer la zona entera y asignar el rubro después**, en vez de buscar rubro
por rubro:

- **Nearby Search** (no Text Search), ordenado **por distancia**.
- **Sin lista de lo que queremos**: se excluye por **tipo principal** lo que
  seguro no es cliente (`excludedPrimaryTypes`) y entra todo lo demás.
- **Si un círculo devuelve 20 (el tope), se parte en 4** y se vuelve a buscar:
  llegar al tope significa que quedaron negocios afuera.
- **Primero el centro**, que es donde más negocios hay por pedido.
- El rubro de cada lead es su tipo de Google, traducido con el catálogo.
  Ojo: en San Pedro el 29% vino con un tipo genérico ("Comercio", "Servicios",
  "Lugar de interés") y 8 de cada 10 de esos no traen ningún tipo específico.
  Ahí la única pista es el nombre; con raíces de palabras se ubica un tercio
  (95 de 307), el resto son nombres sin pista ("Casa Botta", nombres propios).

Es la misma lección que ya había dejado Overture (ver `clasificador.py`):
buscar rubro por rubro ve una fracción de los negocios que sirven.

## Lo que se midió

### 1. Buscar por rubro pierde la mayoría de los negocios

Barrido de estética: 9 pedidos, **4 negocios**. La misma celda del centro:

| Búsqueda (Text Search) | Negocios |
|---|---|
| "centros de estética y peluquerías" + tipo `beauty_salon` (la del catálogo) | 4 |
| "peluquería", sin tipo | 20 (página llena) |
| "centro de estética", sin tipo | 20 (página llena) |

Dos causas: la frase con "y" junta dos rubros y Google la toma casi literal, y
el tipo `beauty_salon` deja afuera a las peluquerías (`hair_salon`), las
barberías (`barber_shop`) y las manicuras (`nail_salon`). Inmobiliarias dio 28
negocios con 9 pedidos: unos 3 por pedido.

### 2. Por zona, con una lista de 50 tipos: mejor, pero incompleto

Nearby Search sobre las mismas 9 celdas de 2 km, con `includedTypes` = 50 tipos
de comercio chico: **98 negocios con 9 pedidos** (unos 11 por pedido), 84 sin
web, ninguno estaba en la base. Pero 8 de las 9 celdas llegaron al tope de 20.

### 3. Excluir lo que no sirve gana a incluir lo que queremos

Mismo círculo, tres filtros (ordenado por distancia):

| Filtro | Basura en 20 (centro / otra celda) |
|---|---|
| Ninguno | 1 / 4 (iglesia, plaza, oficina pública) |
| `excludedPrimaryTypes` (basura) | 0 / 1 |
| `includedTypes` (50 tipos) | 2 / 0 (supermercados) |

Cubriendo a fondo la celda del centro con la exclusión: **905 lugares con 90
pedidos**, y todavía quedaban 133 sub-celdas sin mirar. De esos 905, unos 559
son comercios o servicios chicos, y **solo 258 tienen un tipo de la lista de
50**. Unos 115 de los que faltan Google los tiene como `store` o `service` a
secas: forrajería, cerrajería, bicicletería, santería, escapes, fábrica de
pastas. Son justo los negocios atendidos por su dueño. Una lista de "lo que
queremos" no los encuentra nunca.

Lo que más espacio ocupa sin ser cliente: alojamiento (150 de 905, casi todo
departamentos y quintas de alquiler), fábricas, oficinas de empresas grandes,
financieras, escuelas y lugares sin tipo. Esos van a la lista de exclusión.

### 4. Lo que cuesta

- Google cobra **por pedido**, no por negocio, y Nearby devuelve **20 como
  máximo, sin páginas**.
- En el centro de San Pedro, unos 2,8 negocios con teléfono y sin web por
  pedido. Por rubro, entre 0,4 y 3 negocios por pedido en total.
- Cubrir una ciudad de ~60.000 habitantes entera cuesta **varios cientos de
  pedidos** (estimado, no medido de punta a punta). Por eso el barrido frena en
  el presupuesto y se retoma donde quedó.

## Lo que dice la documentación de Google

- **No hay forma de bajar todos los lugares de un área.** La API es de búsqueda
  y cada búsqueda tiene tope.
- **Text Search**: 60 resultados como máximo (3 páginas de 20), una sola frase
  y **un solo** `includedType`. `locationRestriction` solo acepta rectángulo.
- **Nearby Search**: sin frase, círculo de hasta 50 km, **20 resultados como
  máximo y sin páginas**. Acepta hasta **50 tipos** por cada lista
  (`includedTypes`, `excludedTypes`, `includedPrimaryTypes`,
  `excludedPrimaryTypes`). `rankPreference`: `POPULARITY` (por defecto) o
  `DISTANCE`.
- Sin tipos y ordenado por popularidad, Nearby devuelve plazas, hospitales y
  hoteles (probado en Baradero el 27/11: ningún cliente en 20).
- Los tipos válidos son los de la Tabla A (`prospeccion/tipos_google.py`).
  `optician`, `accounting`, `pilates_studio`, `psychologist`, `travel_agency` y
  `place_of_worship` no están en la copia del 27/11/2026.

Fuentes: [Nearby Search (New)](https://developers.google.com/maps/documentation/places/web-service/nearby-search),
[Text Search (New)](https://developers.google.com/maps/documentation/places/web-service/text-search),
[Tipos de lugar](https://developers.google.com/maps/documentation/places/web-service/place-types).

## Cómo lo hacen otros

Es un problema común y la receta es siempre la misma: grilla de celdas,
búsqueda con algún filtro por celda, **partir la celda que llega al tope** y
sacar repetidos por `place_id`. Lo hacen con hexágonos H3, con quadtree o
agregando puntos a mitad de radio:
[Apify, límites de la Places API](https://blog.apify.com/google-places-api-limits/),
[Apify Radar Search](https://apify.com/alexey/google-maps-radar-search).

La alternativa de "bajar todo" es un dataset abierto como Overture, pero en
Argentina viene con baja confianza (un análisis de 2024 da 0,4% de lugares con
confianza alta) y con los Facebook numéricos que ya inflaron `SOLO_REDES`.

## Errores que no hay que repetir

- **Un script de prueba que importa otro script de prueba lo vuelve a correr**
  si ese no tiene `if __name__ == "__main__"`. Así se gastaron 9 pedidos de más.
- **Los pedidos hechos por fuera del barrido no los cuenta la cuota de la app.**
  Una prueba a mano gasta del mismo free tier de 1.000 sin que el tope de 900 se
  entere.
