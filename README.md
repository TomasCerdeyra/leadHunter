# LeadHunter

Encuentra **negocios de una ciudad que no tienen página web** (o la tienen rota o vieja) y arma una base de datos con su teléfono, email y redes.

Le das una ciudad, LeadHunter la recorre con Google Maps, revisa la web de cada negocio y te deja una lista ordenada de los mejores prospectos para ofrecerles una página.

```mermaid
flowchart LR
    A["🗺️ Elegís una ciudad"] --> B["🔎 Busca los negocios<br/>en Google Maps"]
    B --> C["🌐 Revisa la web<br/>de cada uno"]
    C --> D["📋 Base de prospectos<br/>con teléfono, email y puntaje"]
```

![Lista de prospectos en el panel](docs/img/prospectos.png)

<sub>Las capturas usan negocios inventados.</sub>

## Qué necesitás

| | Para qué | Costo |
|---|---|---|
| **Python 3.13** y **[uv](https://docs.astral.sh/uv/)** | Correr el programa | Gratis |
| Una cuenta de **Google Cloud** | Buscar los negocios (Places API) | 1.000 pedidos por mes gratis |
| Una cuenta de **[Supabase](https://supabase.com)** | Guardar la base de datos | Plan gratis (500 MB) |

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

4. Abrí `.env` y completá dos cosas:
   - `DATABASE_URL`: la dirección de tu base en Supabase → [cómo sacarla](docs/supabase.md)
   - `GOOGLE_MAPS_API_KEY`: tu clave de Google → [cómo sacarla](docs/google.md)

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

### 1. Barrer una ciudad

En **Barrer**, escribí la ciudad (por ejemplo `San Pedro, Buenos Aires`), cuántos pedidos a Google querés gastar, y tocá **Barrer**. Cuando termina, LeadHunter revisa solo la web de cada negocio nuevo.

Si los pedidos se terminan antes, la ciudad queda **en curso**: **Seguir** continúa desde donde quedó, sin volver a pagar lo ya buscado.

![Página para barrer una ciudad](docs/img/barrido.png)

### 2. Ver los prospectos

En **Prospectos** están los negocios ordenados por puntaje: los de arriba son los que más necesitan una web y son más fáciles de contactar. Cada uno tiene botones para escribirle por WhatsApp o abrir su Instagram, y si lo tocás ves su ficha completa.

Con **Solo con celular** quedan los que tienen un número al que se puede escribir por WhatsApp.

### 3. Ver qué rubros conviene

**Análisis** muestra, por ciudad, qué rubros tienen más negocios sin página web.

![Análisis de rubros sin página web](docs/img/analisis.png)

### También desde el celular

El panel se adapta al teléfono. Para abrirlo desde otro dispositivo, mirá [Ver el panel desde el celular](docs/instalacion.md#ver-el-panel-desde-el-celular).

<img src="docs/img/celular.png" alt="Panel en el celular" width="300">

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
