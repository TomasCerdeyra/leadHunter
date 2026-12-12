# LeadHunter

[![tests](https://github.com/TomasCerdeyra/leadhunter/actions/workflows/tests.yml/badge.svg)](https://github.com/TomasCerdeyra/leadhunter/actions/workflows/tests.yml)
[![versión](https://img.shields.io/github/v/release/TomasCerdeyra/leadHunter?label=versi%C3%B3n)](https://github.com/TomasCerdeyra/leadHunter/releases/latest)

> [!NOTE]
> **Nueva versión v1.1.0:** mapa de prospectos y barrido en vivo. [Mirá las novedades](https://github.com/TomasCerdeyra/leadHunter/releases/tag/v1.1.0).

<sub>**EN:** finds local businesses with no website through Google Places, checks their sites and ranks them as sales leads. Docs in Spanish.</sub>

Encuentra **negocios de una ciudad que no tienen página web** (o la tienen rota o vieja) y arma una base de datos con su teléfono, email y redes.

Le das una ciudad, LeadHunter la recorre con Google Maps, revisa la web de cada negocio y te deja una lista ordenada de los mejores prospectos para ofrecerles una página.

```mermaid
flowchart LR
    A["🗺️ Elegís una ciudad"] --> B["🔎 Busca los negocios<br/>en Google Maps"]
    B --> C["🌐 Revisa la web<br/>de cada uno"]
    C --> D["📋 Base de prospectos<br/>con teléfono, email y puntaje"]
```

![Ver los prospectos y recorrerlos en el mapa](docs/img/demo.gif)

<sub>Las capturas usan negocios inventados.</sub>

## Qué necesitás

| | Para qué | Costo |
|---|---|---|
| **[uv](https://docs.astral.sh/uv/)** | Instalar y correr el programa (baja Python 3.13 solo) | Gratis |
| Una cuenta de **Google Cloud** | Buscar los negocios (Places API) | 1.000 pedidos por mes gratis |

## Instalación en 5 pasos

Los comandos son los mismos en Mac, Linux y Windows, salvo dos que se indican abajo.

```bash
# 1. Bajar el proyecto
git clone https://github.com/TomasCerdeyra/leadhunter.git
cd leadhunter

# 2. Instalar las dependencias
uv sync

# 3. Crear tu archivo de configuración
cp .env.example .env
```

4. Abrí `.env` y completá `GOOGLE_MAPS_API_KEY` con tu clave de Google → [cómo sacarla](docs/google.md)

   La base de datos es un archivo local que se crea solo. Si la preferís en la nube, podés usar [Supabase](docs/supabase.md) (opcional).

> **En Windows** usá PowerShell. Instalá uv con
> `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`,
> y para el paso 3 escribí `copy .env.example .env`. También necesitás [Git](https://git-scm.com/download/win).

```bash
# 5. Arrancar
uv run leadhunter servicio
```

Abrí **http://127.0.0.1:8777** en el navegador. La primera vez crea las tablas solo.

¿Algo no anda? La guía completa, con los errores típicos, está en [docs/instalacion.md](docs/instalacion.md).

## Cómo se usa

### 1. Elegir cuántos pedidos a Google gastar

La primera vez que abrís el panel aparece este cartel. Al cerrarlo con **Entendido** te lleva a Barrer, que es por donde se empieza. Después lo abrís cuando quieras con el engranaje ⚙.

> **Importante:** Google da **1.000 pedidos gratis por mes**. Pasado eso, cada pedido se cobra en tu cuenta de Google.

LeadHunter viene con un tope de **200 pedidos por día y 900 por mes**, para que nunca pases de lo gratis. Lo podés cambiar ahí mismo:

- **Gastar todo el mes en un día:** poné 1.000 por día y 1.000 por mes.
- **Pasar de lo gratis:** subí el tope del mes. El panel te pide confirmar que sabés que Google lo va a cobrar.
- **Volver a lo recomendado** deja otra vez 200 y 900.

Como referencia, con 900 pedidos se encuentran unos **2.500 negocios**. Depende de la ciudad: donde hay más comercios juntos, cada pedido trae más.

En el mismo cartel podés elegir el **país donde buscás**. Es opcional: con «Todos los países», al escribir una ciudad te muestra las opciones de cada país. Con un país elegido, la búsqueda es más rápida y solo te muestra ciudades de ahí.

![Cartel para configurar los pedidos a Google](docs/img/configuracion.png)

### 2. Barrer una ciudad

En **Barrer**, escribí el nombre completo de la ciudad (por ejemplo `San Pedro`) y apretá Enter. Te muestra los lugares con ese nombre, con su provincia y su país, para que elijas el correcto. Después poné cuántos pedidos a Google querés gastar y tocá **Barrer**. Funciona en cualquier país, sin configurar nada. Cuando termina, LeadHunter revisa solo la web de cada negocio nuevo.

Mientras barre la zona entera, un mapa muestra la ciudad partida en zonas: en verde lo ya barrido, en gris lo que falta y en amarillo la que está buscando en ese momento. Cuando termina, el mapa se cierra y te dice dónde ver los negocios nuevos.

Si los pedidos se terminan antes, la ciudad queda **en curso**: **Seguir** continúa desde donde quedó, sin volver a pagar lo ya buscado.

![Página para barrer una ciudad](docs/img/barrido.png)

### 3. Ver los prospectos

En **Prospectos** están los negocios ordenados por puntaje: los de arriba son los que más necesitan una web y son más fáciles de contactar. Cada uno tiene botones para escribirle por WhatsApp o abrir su Instagram, y si lo tocás ves su ficha completa.

Con **Solo con celular** quedan los que tienen un número al que se puede escribir por WhatsApp.

![Lista de prospectos en el panel](docs/img/prospectos.png)

### 4. Recorrer el mapa

En **Mapa** elegís una ciudad y ves sus prospectos sobre el mapa, con el límite de la ciudad y, en gris, las zonas que todavía faltan barrer. El color de cada punto es su puntaje: verde 80 o más, amarillo de 60 a 79, gris menos de 60. La lista de la izquierda muestra solo los negocios que se ven en el mapa, de mejor a peor puntaje: si acercás el mapa a un barrio, la lista queda en ese barrio. Si tocás un negocio de la lista, el mapa va hasta él. Si tocás un punto, se abre su tarjeta con el teléfono, el WhatsApp y sus redes. En la ficha de Prospectos, **ver en el mapa** te lleva directo a ese negocio. El mapa es de OpenStreetMap y necesita internet.

![Mapa de una ciudad con las zonas que faltan barrer](docs/img/mapa.png)

### 5. Ver qué rubros conviene

**Análisis** muestra, por ciudad, qué rubros tienen más negocios sin página web. Al final está el estado del programa: la base, el agente y la revisión de webs.

![Análisis de rubros sin página web](docs/img/analisis.png)

## Para desarrollar

```bash
uv sync                                        # dependencias, también las de desarrollo
uv run pytest -q                               # tests: ninguno usa internet
uvx ruff check . && uvx ruff format --check .  # estilo
```

| Carpeta | Qué tiene |
|---|---|
| `leadhunter/prospeccion/` | La búsqueda en Google Maps: el barrido por cuadrícula y los rubros |
| `leadhunter/auditoria/` | La revisión de cada web y la lectura de teléfonos |
| `leadhunter/web/` | El panel: FastAPI y una sola página HTML |
| `leadhunter/cli.py` | Los comandos de la terminal |
| `migrations/` | Los cambios de la base, con Alembic |
| `tests/` | Las pruebas, con pytest. Las llamadas a internet están simuladas |

Las pruebas corren en Linux, Windows y Mac en cada subida. Cómo funciona por dentro: [docs/como-funciona.md](docs/como-funciona.md).

Los pull requests van a la rama **`develop`**, no a `main`: ahí se juntan los cambios y se prueban. `main` es la versión estable, la que baja quien instala el programa, y recibe lo de `develop` cuando está probado.

Si querés sumar algo, leé **[cómo contribuir](CONTRIBUTING.md)**: cómo probar los cambios, cómo escribir los commits y cómo mandar un pull request.

## Documentación

| Guía | Qué tiene |
|---|---|
| [Instalación](docs/instalacion.md) | Paso a paso y solución de problemas |
| [Clave de Google](docs/google.md) | Cómo sacarla, cuánto cuesta y cómo no gastar de más |
| [Base en la nube](docs/supabase.md) | Opcional: usar Supabase en vez del archivo local |
| [Cómo funciona](docs/como-funciona.md) | Qué hace por dentro, con diagramas |
| [Comandos](docs/comandos.md) | Lo que se puede hacer desde la terminal |
| [Aviso legal](docs/aviso-legal.md) | **Leelo antes de usarlo** |

## Aviso legal

LeadHunter es una herramienta. **Cada persona que la usa es responsable** de cumplir los términos de Google Maps Platform, las leyes de protección de datos y las normas sobre comunicaciones comerciales de su país. El software se entrega "tal cual", sin garantías. Detalle en [docs/aviso-legal.md](docs/aviso-legal.md).

## Licencia

[MIT](LICENSE).
