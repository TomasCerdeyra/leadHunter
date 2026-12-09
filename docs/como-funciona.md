# Cómo funciona

LeadHunter hace tres cosas, siempre en el mismo orden: **busca** los negocios de una ciudad, **revisa** la web de cada uno y **guarda** el resultado con un puntaje.

```mermaid
flowchart LR
    subgraph P["1 · Buscar"]
        A["Ciudad"] --> B["Google Maps<br/>(Places API)"]
    end
    subgraph R["2 · Revisar"]
        C["Visita la web<br/>de cada negocio"] --> D["Diagnóstico<br/>+ contactos"]
    end
    subgraph G["3 · Guardar"]
        E["Base de datos<br/>con puntaje"]
    end
    B --> C
    D --> E
```

## 1. Buscar los negocios

Vos elegís la ciudad y cuántos pedidos gastar, desde la sección **Barrer** del panel.

LeadHunter divide la ciudad en una cuadrícula y le pide a Google los negocios de cada cuadrado, **empezando por el centro**. Cada pedido trae como máximo 20 negocios. Si un cuadrado vuelve lleno, probablemente hay más, así que lo parte en 4 y vuelve a preguntar.

```mermaid
flowchart TD
    A["Cuadrado de 2 km"] --> B{"¿Google devolvió<br/>20 negocios?"}
    B -- "No: ya están todos" --> C["Listo ✅"]
    B -- "Sí: puede haber más" --> D["Partirlo en 4<br/>cuadrados más chicos"]
    D --> A
```

Así, el centro (donde hay muchos negocios) se mira en detalle, y las afueras (donde hay pocos) se resuelven con pocos pedidos.

Lo que **nunca** va a comprar una página a un freelance (hoteles, escuelas, bancos, iglesias, oficinas públicas, fábricas) se excluye en el mismo pedido.

**Si se cortan los pedidos**, los cuadrados que faltan quedan guardados. **Seguir** continúa desde ahí, sin volver a pagar lo ya buscado.

Hay un segundo modo, **Por rubros**, que busca por texto ("gimnasio", "peluquería"). Sirve para algo puntual, pero se pierde muchos negocios: Google tiene a muchos comercios chicos cargados como "tienda" o "servicio" a secas.

## 2. Revisar cada negocio

Por cada negocio nuevo, LeadHunter visita su web (si tiene) y le pone un **diagnóstico**:

```mermaid
flowchart TD
    A["Negocio"] --> B{"¿Tiene web?"}
    B -- "No" --> C{"¿Tiene Instagram o Facebook<br/>con su nombre?"}
    C -- "Sí" --> SR["SOLO_REDES"]
    C -- "No" --> SW["SIN_WEB"]
    B -- "Sí" --> D{"¿Abre?"}
    D -- "No" --> WC["WEB_CAIDA"]
    D -- "Sí" --> E{"¿Tiene problemas?<br/>no se ve en celular,<br/>tarda mucho, sin HTTPS"}
    E -- "Sí" --> WD["WEB_DEFICIENTE"]
    E -- "No" --> F{"¿Es muy vieja?<br/>Flash, © 2011..."}
    F -- "Sí" --> WV["WEB_VIEJA"]
    F -- "No" --> OK["WEB_OK"]
```

| Diagnóstico | Qué significa | ¿Es prospecto? |
|---|---|---|
| `SOLO_REDES` | Solo tiene redes sociales | Sí, el mejor |
| `SIN_WEB` | No tiene nada | Sí |
| `WEB_CAIDA` | Tiene dominio pero no abre | Sí |
| `WEB_DEFICIENTE` | Abre, pero con problemas que se pueden medir | Sí |
| `WEB_VIEJA` | Anda, pero es de hace más de 10 años | Para remodelar |
| `WEB_OK` | Anda bien | No |

Algunos casos que parecen una web y no lo son, o que parecen rotos y no lo están:

- **No es su web.** Si la "web" es una ficha en una guía, un menú en una plataforma de pedidos o una página de turnos, cuenta como `SIN_WEB` (o `SOLO_REDES` si tiene un perfil con nombre). Lo mismo si el dominio solo redirige a Instagram o a WhatsApp. En ese último caso, el número de WhatsApp queda como teléfono del negocio.
- **Tienda cerrada.** Una tienda online dada de baja o suspendida cuenta como `SIN_WEB`.
- **Armada con JavaScript.** Muchas webs modernas llegan vacías y se completan en el navegador. A esas no se las marca por tener poco texto.
- **Protegida contra robots.** Si la web muestra un control anti-robots, está viva pero no se puede revisar. Queda como `WEB_OK`, no como caída.

En la misma visita busca **teléfonos, email, Instagram, Facebook y WhatsApp** publicados en la web. Ningún teléfono se pierde: si la web no tiene, queda el que dio Google.

Solo se descarta un negocio sin **ninguna** forma de contacto.

## 3. El puntaje

Cada negocio tiene un puntaje de **0 a 100** que dice qué tan buen prospecto es. Suma cuatro partes:

```mermaid
pie showData
    title De dónde salen los 100 puntos
    "Necesita web" : 30
    "Se lo puede contactar" : 25
    "Está activo" : 25
    "Tiene clientela" : 20
```

| Parte | Puntos | Cómo se gana |
|---|---|---|
| **Necesita web** | hasta 30 | Sin web o solo redes: 30. Web caída: 25. Vieja: 20. Deficiente: 15 |
| **Se lo puede contactar** | hasta 25 | Celular: 25. Otro teléfono: 15. Solo email: 10. Instagram suma 5 |
| **Está activo** | hasta 25 | Una reseña en Google del último año: 25. WhatsApp publicado: 20. Web que responde: 15 |
| **Tiene clientela** | hasta 20 | Por cantidad de reseñas: 50 o más dan 20 |

Un negocio que Google marca como **cerrado** no pasa de 10.

En el panel: **70+** son buenos, **80+** muy buenos y **90+** los mejores para llamar primero.

## Los teléfonos argentinos

Google suele escribir los celulares **sin el 9** (`+54 3329 56-8123` en vez de `+54 9 3329 56-8123`), y así no se distinguen de un fijo. LeadHunter los reconoce así:

- En las ciudades con característica de **4 cifras** (como 3329 para San Pedro y Baradero), los fijos tienen 6 cifras y **empiezan con 4**. Cualquier otro es celular, y se le agrega el 9.
- En las de 2 o 3 cifras (Buenos Aires, La Plata) no se puede saber. Igual el link de WhatsApp prueba como celular.

## Lo que queda corriendo

`uv run leadhunter servicio` deja prendidos el panel y un proceso que **revisa** los negocios nuevos. Ese proceso **nunca sale a buscar por su cuenta**: los pedidos a Google solo salen cuando vos largás un barrido.

```mermaid
flowchart LR
    U["Vos, desde el panel"] -- "Barrer" --> G["Google<br/>(gasta pedidos)"]
    G --> BD[("Base de datos")]
    S["Proceso de fondo"] -- "revisa webs<br/>(gratis)" --> BD
    BD --> P["Panel: lista,<br/>filtros y fichas"]
```

**Los frenos:**

- Tope de pedidos a Google por día (200) y por mes (900). Se cambian en **Configuración** (⚙).
- Al 90 % del espacio de la base, no larga barridos nuevos.
- Un barrido por vez.

## Con qué está hecho

| | |
|---|---|
| Lenguaje | Python 3.13, con [uv](https://docs.astral.sh/uv/) |
| Base de datos | Un archivo SQLite local, o PostgreSQL (Supabase) si se configura. Con SQLAlchemy y Alembic |
| Datos de negocios | Google Places API (New). Alternativas gratis: Overture Maps y OpenStreetMap |
| Revisión de webs | httpx y BeautifulSoup |
| Teléfonos | phonenumbers (la librería de Google) |
| Panel | FastAPI y una sola página HTML |
| Terminal | Typer y Rich |
| Tests | pytest. Ninguno usa internet |

Si querés el detalle de cómo se eligió esta forma de barrer, con las mediciones, está en [barrido-google.md](barrido-google.md).
