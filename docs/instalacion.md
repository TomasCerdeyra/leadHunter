# Instalación

Esta guía te lleva de cero a tener el panel abierto. Tarda unos 10 minutos, casi todos en sacar la clave de Google.

```mermaid
flowchart TD
    A["1. Instalar Python y uv"] --> B["2. Bajar el proyecto"]
    B --> C["3. Sacar la clave de Google"]
    C --> D["4. Completar el archivo .env"]
    D --> E["5. Arrancar y abrir el panel"]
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

## 3. Sacar la clave de Google

Seguí [docs/google.md](google.md). Al final vas a tener una clave que empieza con `AIza`.

## 4. Completar el archivo `.env`

El archivo `.env` guarda tu configuración y tus claves. Se crea copiando el ejemplo:

```bash
cp .env.example .env
```

En Windows: `copy .env.example .env`.

Abrilo con cualquier editor de texto y completá tu clave de Google:

```ini
GOOGLE_MAPS_API_KEY=AIza...
```

Nada más. La base de datos es un archivo, `leadhunter.db`, que se crea solo en la carpeta del proyecto. Todo lo demás ya tiene un valor razonable. Cada línea del archivo explica para qué sirve.

**El país no hace falta configurarlo.** Cuando escribís una ciudad en el panel, LeadHunter la busca en todo el mundo y te muestra las opciones: "Rosario, Santa Fe, Argentina", "Rosario, Colonia, Uruguay"... Elegís una y el país sale de ahí. Con ese país se busca en Google y se leen los teléfonos de esos negocios.

Si siempre buscás en el mismo país, elegilo en el engranaje ⚙ del panel, en **País donde buscás**: las opciones aparecen más rápido y solo de ese país. También se puede fijar en el `.env` con su código de dos letras (lo que elijas en el panel tiene prioridad):

```ini
PAIS=AR
```

Cualquier ciudad o pueblo sirve, no hay una lista fija. Las que ya barriste aparecen como sugerencia para elegirlas más rápido.

> **Importante:** el `.env` tiene tus claves. No lo compartas ni lo subas a ningún repositorio (el proyecto ya lo ignora en git).

## 5. Arrancar

```bash
uv run leadhunter servicio
```

La primera vez crea las tablas de la base. Después abrí **http://127.0.0.1:8777** en el navegador.

Para cortarlo, `Ctrl+C` en la terminal. Lo que ya se guardó queda en la base.

## Base en la nube (opcional)

Por defecto todo queda en `leadhunter.db`, en tu computadora. Para hacer una copia de seguridad, copiá ese archivo con el servicio apagado.

Si preferís la base en la nube, por ejemplo para no depender de una sola computadora, podés usar **Supabase** (gratis hasta 500 MB):

1. Seguí [docs/supabase.md](supabase.md). Al final vas a tener una dirección que empieza con `postgresql://`.
2. Agregala en `.env`:

   ```ini
   DATABASE_URL=postgresql://postgres.abcd1234:tu-contraseña@aws-0-sa-east-1.pooler.supabase.com:5432/postgres
   ```

3. Reiniciá el servicio. La primera vez crea las tablas en Supabase.

Con `DATABASE_URL` completa se usa esa base; vacía o sin esa línea, el archivo local. Los datos no se pasan solos de una base a la otra.

## Ver el panel desde el celular

Por defecto el panel solo se abre desde la misma computadora. Para abrirlo desde otro dispositivo de tu red:

1. En `.env`, poné `PANEL_HOST=0.0.0.0` y una contraseña en `PANEL_PASSWORD`.
2. Reiniciá el servicio.
3. Desde el celular, entrá a `http://IP-DE-TU-COMPUTADORA:8777` con usuario `admin` (o el que pongas en `PANEL_USUARIO`) y esa contraseña.

Sin contraseña, el programa no arranca abierto a la red: es a propósito.

## Problemas comunes

| Lo que ves | Qué pasa | Qué hacer |
|---|---|---|
| `tenant/user ... not found` o la base no responde | Si usás Supabase: pausó el proyecto por inactividad (pasa en el plan gratis tras una semana sin uso) | Entrá a [supabase.com](https://supabase.com), abrí el proyecto y tocá **Restore** |
| `password authentication failed` | La contraseña de la base está mal | En Supabase: Project Settings → Database → Reset database password, y actualizá `.env` |
| La página Barrer dice que no puede barrer | Falta `GOOGLE_MAPS_API_KEY` | Volvé al paso 3 |
| Google contesta `REQUEST_DENIED` o 403 | La API no está habilitada o la clave está restringida a otra API | Revisá los pasos 3 y 4 de [docs/google.md](google.md) |
| `address already in use` | Ya hay un LeadHunter corriendo en ese puerto | Cerrá el otro, o cambiá `PANEL_PUERTO` |
