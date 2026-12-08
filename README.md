# LeadHunter

Encuentra **negocios de una ciudad que no tienen página web** (o la tienen rota o vieja) y arma una base de datos con su teléfono, email y redes.

Le das una ciudad, LeadHunter la recorre con Google Maps, revisa la web de cada negocio y te deja una lista ordenada de los mejores prospectos para ofrecerles una página.

```mermaid
flowchart LR
    A["🗺️ Elegís una ciudad"] --> B["🔎 Busca los negocios<br/>en Google Maps"]
    B --> C["🌐 Revisa la web<br/>de cada uno"]
    C --> D["📋 Base de prospectos<br/>con teléfono, email y puntaje"]
```

## Qué necesitás

| | Para qué | Costo |
|---|---|---|
| **Python 3.13** y **[uv](https://docs.astral.sh/uv/)** | Correr el programa | Gratis |
| Una cuenta de **Google Cloud** | Buscar los negocios (Places API) | 1.000 pedidos por mes gratis |
| Una cuenta de **[Supabase](https://supabase.com)** | Guardar la base de datos | Plan gratis (500 MB) |

## Instalación en 5 pasos

```bash
# 1. Bajar el proyecto
git clone https://github.com/TomasCerdeyra/leadhunter.git
cd leadhunter

# 2. Instalar las dependencias
uv sync

# 3. Crear tu archivo de configuración
cp .env.example .env
```

4. Abrí `.env` y completá dos cosas:
   - `DATABASE_URL`: la dirección de tu base en Supabase → [cómo sacarla](docs/supabase.md)
   - `GOOGLE_MAPS_API_KEY`: tu clave de Google → [cómo sacarla](docs/google.md)

```bash
# 5. Arrancar
uv run leadhunter servicio
```

Abrí **http://127.0.0.1:8777** en el navegador. La primera vez crea las tablas solo.

¿Algo no anda? La guía completa, con los errores típicos, está en [docs/instalacion.md](docs/instalacion.md).

## Cómo se usa

1. En el panel, entrá a **Barrido**.
2. Escribí una ciudad (por ejemplo `San Pedro, Buenos Aires`) y cuántos pedidos a Google querés gastar.
3. Tocá **Barrer**. Al terminar, LeadHunter revisa la web de cada negocio nuevo.
4. En **Leads** ves la lista, con filtros y ordenada por puntaje.

Si el barrido se corta (por ejemplo, porque se terminaron los pedidos del día), **Retomar** sigue desde donde quedó sin volver a pagar lo ya buscado.

## Documentación

| Guía | Qué tiene |
|---|---|
| [Instalación](docs/instalacion.md) | Paso a paso y solución de problemas |
| [Clave de Google](docs/google.md) | Cómo sacarla, cuánto cuesta y cómo no gastar de más |
| [Base en Supabase](docs/supabase.md) | Cómo crearla y conectarla |
| [Cómo funciona](docs/como-funciona.md) | Qué hace por dentro, con diagramas |
| [Comandos](docs/comandos.md) | Lo que se puede hacer desde la terminal |
| [Aviso legal](docs/aviso-legal.md) | **Leelo antes de usarlo** |

## Aviso legal

LeadHunter es una herramienta. **Cada persona que la usa es responsable** de cumplir los términos de Google Maps Platform, las leyes de protección de datos y las normas sobre comunicaciones comerciales de su país. El software se entrega "tal cual", sin garantías. Detalle en [docs/aviso-legal.md](docs/aviso-legal.md).

## Licencia

[MIT](LICENSE).
