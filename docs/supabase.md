# La base en la nube (Supabase, opcional)

**No hace falta para usar LeadHunter.** Por defecto todo se guarda en un archivo local, `leadhunter.db`, sin crear ninguna cuenta.

Usá una base en la nube si querés que tus datos no dependan de una sola computadora. LeadHunter funciona con cualquier base **PostgreSQL**, y la forma más simple de tener una gratis es [Supabase](https://supabase.com).

## Paso a paso

### 1. Crear el proyecto

1. Entrá a [supabase.com](https://supabase.com) y creá una cuenta (podés usar la de GitHub).
2. Tocá **New project**.
3. Elegí un nombre, una **contraseña para la base** (guardala, la vas a necesitar) y la región más cercana (para Argentina, **South America (São Paulo)**).
4. Tocá **Create new project** y esperá un par de minutos a que termine.

### 2. Copiar la dirección de conexión

1. Arriba, tocá **Connect**.
2. Elegí la pestaña de **Connection string** y la opción **Session pooler**.
3. Copiá la dirección. Se parece a esta:

```
postgresql://postgres.abcd1234:[YOUR-PASSWORD]@aws-0-sa-east-1.pooler.supabase.com:5432/postgres
```

4. Reemplazá `[YOUR-PASSWORD]` (con los corchetes) por la contraseña que elegiste en el paso 1.

> Usá la del **Session pooler**, no la "Direct connection": la directa no funciona en muchas redes hogareñas.

### 3. Ponerla en LeadHunter

En tu archivo `.env`:

```ini
DATABASE_URL=postgresql://postgres.abcd1234:tu-contraseña@aws-0-sa-east-1.pooler.supabase.com:5432/postgres
```

No hace falta crear tablas a mano: LeadHunter las crea solo la primera vez que arranca.

## Lo que conviene saber del plan gratis

- **500 MB de espacio.** Alcanza para decenas de miles de negocios. LeadHunter frena los barridos nuevos al 90 % para no llenarla. El comando `uv run leadhunter salud` te dice cuánto ocupa.
- **Se pausa tras una semana sin uso.** Si la base deja de responder, entrá a Supabase, abrí el proyecto y tocá **Restore**. Los datos no se pierden.
- **Liberar espacio:** la base es tuya y la manejás vos, desde el panel de Supabase. Tené en cuenta lo que dice el [aviso legal](aviso-legal.md) sobre cuánto tiempo se pueden guardar los datos de Google.

## ¿Otra base PostgreSQL?

Funciona con cualquier PostgreSQL. Poné su dirección en `DATABASE_URL` con el formato `postgresql://usuario:contraseña@servidor:puerto/base`.
