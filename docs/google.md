# La clave de Google (Places API)

LeadHunter busca los negocios en Google Maps a través de la **Places API (New)**. Para usarla necesitás una clave propia.

## Cuánto cuesta

Google cobra **por pedido**, no por negocio encontrado. Cada pedido trae hasta 20 negocios.

- Los primeros **1.000 pedidos de cada mes son gratis**.
- Pasado eso, cada 1.000 pedidos cuestan alrededor de **US$ 40**. Los precios cambian: revisá la [lista de precios de Google](https://developers.google.com/maps/billing-and-pricing/pricing) antes de usarlo.

Para que no te llegue una factura sorpresa, LeadHunter tiene **dos topes** que frenan antes de cada pedido:

| Tope | Valor por defecto |
|---|---|
| Por día | 200 pedidos |
| Por mes | 900 pedidos |

Con los valores por defecto nunca pasás de los 1.000 gratis.

**Para cambiarlos**, entrá a **Configuración** en el panel (el engranaje ⚙), en **Pedidos a Google**. Por ejemplo, para gastar los 1.000 gratis en un solo día, poné 1.000 por día y 1.000 por mes. Para pasar de 1.000 por mes, el panel te pide confirmar que sabés que Google lo va a cobrar. Ese gasto es tu responsabilidad. **Volver a lo recomendado** deja los valores por defecto.

Los valores por defecto se pueden cambiar también en el `.env` (`GOOGLE_CUOTA_DIARIA` y `GOOGLE_CUOTA_MENSUAL`). Lo que guardes en el panel tiene prioridad.

> **Como referencia:** barrer casi entera San Pedro (Buenos Aires, unos 50.000 habitantes) llevó 420 pedidos y trajo cerca de 1.500 negocios.

## Paso a paso

### 1. Crear un proyecto

1. Entrá a [console.cloud.google.com](https://console.cloud.google.com) con tu cuenta de Google.
2. Arriba, al lado del logo, abrí el selector de proyectos y tocá **Proyecto nuevo**.
3. Ponele un nombre (por ejemplo `leadhunter`) y tocá **Crear**.

### 2. Activar la facturación

Google pide una tarjeta aunque no gastes nada. Sin facturación la API no responde.

1. Menú ☰ → **Facturación**.
2. Vinculá una cuenta de facturación al proyecto (o creá una).

### 3. Habilitar la Places API (New)

1. Menú ☰ → **APIs y servicios** → **Biblioteca**.
2. Buscá **Places API (New)**. Ojo: tiene que decir **(New)**, la vieja no sirve.
3. Tocá **Habilitar**.

### 4. Crear la clave

1. Menú ☰ → **APIs y servicios** → **Credenciales**.
2. **Crear credenciales** → **Clave de API**.
3. Copiá la clave (empieza con `AIza`).
4. Recomendado: tocá **Editar clave** → **Restricciones de API** → **Restringir clave** y elegí solo **Places API (New)**. Así, si la clave se filtra, no sirve para otra cosa.

### 5. Ponerla en LeadHunter

En tu archivo `.env`:

```ini
GOOGLE_MAPS_API_KEY=AIza...
```

Reiniciá el servicio. En el panel, la sección **Barrer** ya debería dejarte barrer.

## Un tope extra, del lado de Google (opcional)

Los topes de LeadHunter alcanzan, pero si querés una segunda red de seguridad:

1. **APIs y servicios** → **Places API (New)** → **Cuotas y límites del sistema**.
2. Bajá el límite de pedidos por día (por ejemplo, a 300).

También podés crear una **alerta de presupuesto** en **Facturación** → **Presupuestos y alertas**, para que te avise por email si el gasto pasa de cero.
