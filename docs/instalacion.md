# Instalación

Esta guía te lleva de cero a tener el panel abierto. Tarda unos 15 minutos, casi todos en crear las cuentas de Google y Supabase.

```mermaid
flowchart TD
    A["1. Instalar Python y uv"] --> B["2. Bajar el proyecto"]
    B --> C["3. Crear la base en Supabase"]
    C --> D["4. Sacar la clave de Google"]
    D --> E["5. Completar el archivo .env"]
    E --> F["6. Arrancar y abrir el panel"]
```

## 1. Instalar Python y uv

LeadHunter usa **Python 3.13** y **uv**, una herramienta que instala todo lo que el proyecto necesita.

Instalá uv siguiendo [su guía oficial](https://docs.astral.sh/uv/getting-started/installation/). En Mac o Linux alcanza con:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

En Windows, abrí **PowerShell** y pegá:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Cerrá y volvé a abrir PowerShell para que reconozca el comando `uv`. En Windows también necesitás [Git](https://git-scm.com/download/win) para bajar el proyecto.

No hace falta instalar Python aparte: uv baja la versión correcta solo.

## 2. Bajar el proyecto

```bash
git clone https://github.com/TomasCerdeyra/leadhunter.git
cd leadhunter
uv sync
```

`uv sync` instala las dependencias. Si termina sin errores, está listo.

## 3. Crear la base en Supabase

Seguí [docs/supabase.md](supabase.md). Al final vas a tener una dirección que empieza con `postgresql://`.

## 4. Sacar la clave de Google

Seguí [docs/google.md](google.md). Al final vas a tener una clave que empieza con `AIza`.

## 5. Completar el archivo `.env`

El archivo `.env` guarda tu configuración y tus claves. Se crea copiando el ejemplo:

```bash
cp .env.example .env
```

En Windows: `copy .env.example .env`.

Abrilo con cualquier editor de texto y completá:

```ini
DATABASE_URL=postgresql://postgres.abcd1234:tu-contraseña@aws-0-sa-east-1.pooler.supabase.com:5432/postgres
GOOGLE_MAPS_API_KEY=AIza...
```

Todo lo demás ya tiene un valor razonable. Cada línea del archivo explica para qué sirve.

**Si no estás en Argentina**, agregá el código de tu país (dos letras):

```ini
PAIS=MX
```

Con eso, la ciudad que escribas en el panel se busca en tu país. Cualquier ciudad o pueblo sirve, no hay una lista fija. Las que ya barriste aparecen como sugerencia para elegirlas más rápido.

> **Importante:** el `.env` tiene tus claves. No lo compartas ni lo subas a ningún repositorio (el proyecto ya lo ignora en git).

## 6. Arrancar

```bash
uv run leadhunter servicio
```

La primera vez crea las tablas de la base. Después abrí **http://127.0.0.1:8777** en el navegador.

Para cortarlo, `Ctrl+C` en la terminal. Lo que ya se guardó queda en la base.

## Ver el panel desde el celular

Por defecto el panel solo se abre desde la misma computadora. Para abrirlo desde otro dispositivo de tu red:

1. En `.env`, poné `PANEL_HOST=0.0.0.0` y una contraseña en `PANEL_PASSWORD`.
2. Reiniciá el servicio.
3. Desde el celular, entrá a `http://IP-DE-TU-COMPUTADORA:8777` con usuario `admin` (o el que pongas en `PANEL_USUARIO`) y esa contraseña.

Sin contraseña, el programa no arranca abierto a la red: es a propósito.

## Problemas comunes

| Lo que ves | Qué pasa | Qué hacer |
|---|---|---|
| `Falta DATABASE_URL` | No hay `.env` o le falta esa línea | Volvé al paso 5 |
| `tenant/user ... not found` o la base no responde | Supabase pausó el proyecto por inactividad (pasa en el plan gratis tras una semana sin uso) | Entrá a [supabase.com](https://supabase.com), abrí el proyecto y tocá **Restore** |
| `password authentication failed` | La contraseña de la base está mal | En Supabase: Project Settings → Database → Reset database password, y actualizá `.env` |
| La página Barrer dice que no puede barrer | Falta `GOOGLE_MAPS_API_KEY` | Volvé al paso 4 |
| Google contesta `REQUEST_DENIED` o 403 | La API no está habilitada o la clave está restringida a otra API | Revisá los pasos 3 y 4 de [docs/google.md](google.md) |
| `address already in use` | Ya hay un LeadHunter corriendo en ese puerto | Cerrá el otro, o cambiá `PANEL_PUERTO` |
