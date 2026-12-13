# Plan de pruebas

Recorrido para test local, antes de subir nada, y otra vez cuando CloudFront ya sirve la página.

Hay dos terminales abiertas durante la prueba local: una con `sam local` y otra con el servidor del HTML. DynamoDB Local puede quedar en segundo plano.

## 1. Arranque local

Docker Desktop encendido. Desde la raíz del repo:

```powershell
docker compose -f docker-compose.local.yml up -d
python scripts/init_local_db.py
sam build
sam local start-api --env-vars env.local.json
```

Cuando esa terminal diga `Running on http://127.0.0.1:3000`, en otra:

```powershell
python -m http.server 5500 --directory frontend
```

Abrí `http://127.0.0.1:5500/?ws=demo`. En ese host la API por defecto es `http://127.0.0.1:3000`. En `*.cloudfront.net` el default es la HTTP API de Ohio.

- El puerto tiene que ser **5500**. La API solo acepta ese origen. Abrir el archivo con `file://` no guarda en DynamoDB.
- La pastilla de la derecha dice `API: 127.0.0.1:3000`. Debajo está `60 FPS Telemetry`.
- La primera vez en ese navegador y ese workspace, el lienzo es el caso 1 en **Antes** y el tráfico de entrada está en **460 RPS**.
- Si ya habías usado `?ws=demo` en ese navegador, el lienzo vuelve como lo dejaste (`localStorage`, clave `arpa:demo`). El slider de tráfico igual arranca en 460.

`init_local_db.py` no borra datos. Si la tabla ya existe, lo dice y sigue. Un reinicio de la computadora no vacía el volumen. Para dejar la base en cero: `docker compose -f docker-compose.local.yml down -v`, después `up -d` y el script de nuevo.

## 2. Los ocho casos

En cada fila, elegí el caso en el desplegable y pasá de **Antes** a **Después**. Las cifras son las del simulador del lienzo, no las de Bedrock.

| # | Caso | Antes | Después |
| :--- | :--- | :--- | :--- |
| 1 | Síncrono vs. SQS + DLQ | `Orders Lambda` en `THROTTLED 429`, flechas en rojo o ámbar, SLA bajo 75 % y mensajes perdidos mayores que 0. | `Orders SQS + DLQ` en `DLQ ISOLATED`, flujo verde hacia `Worker Lambda` y `Orders Table`, rama hacia `CloudWatch Alarms`. SLA 100 % y 0/s perdidos. |
| 2 | Single-AZ vs. Multi-AZ | Todo en `us-east-2a`. `ALB` y `RDS` en `OUTAGE`. El SLA cae. | Tráfico 50 % / 50 % entre las dos AZ y `RDS Standby (2b)`. SLA 100 %. |
| 3 | Lambda sin reserva vs. 429 | Camino sano, SLA 100 %, partículas verdes. | `THROTTLED 429` en Lambda, `CW Alarm 429` avisa a `SNS On-Call`. |
| 4 | Híbrido Direct Connect + Oracle | `Direct Connect` llega al data center on-premise. SLA 100 %. | `Direct Connect` en `OUTAGE` y `Oracle On-Prem` en `DB LOCKED`. El error sube hasta `Adapter ECS (2b)`. |
| 5 | Operación a ciegas vs. CloudWatch → SNS | `RDS PostgreSQL` en `DB LOCKED`. `CW (Sin Alarma)` no avisa. | `CW DB Alarm` en `ALARM` y el aviso llega a `SNS Ops Team`. |
| 6 | Borde expuesto vs. Route 53 + WAF + IAM | `ALB Sin WAF` en `OUTAGE` y `App Lambda` en `THROTTLED 429`. | `AWS WAF Shield` deja pasar tráfico sano. `IAM Least Priv` responde `403` hacia `S3 Privado`. SLA 100 %. |
| 7 | Tormenta de reintentos vs. Circuit Breaker + ElastiCache | `RDS Saturated` en `DB LOCKED`. El p99 sube por encima de 900 ms. | `ElastiCache Redis` y el circuit breaker dejan el flujo en verde, p99 cerca de 20 ms, SLA 100 %. |
| 8 | Fallo regional vs. Multi-Región | La región `us-east-2` en `OUTAGE`. SLA bajo 20 %. | Aparece `AWS DR Region · us-east-1` con `Route 53 Failover` y DynamoDB global. SLA 100 %. |

**Antes** y **Después** cargan el dibujo fijo de ese caso. No abren un diagrama que hayas guardado.

## 3. Interacción del lienzo

1. Caso 1 en **Después** (SLA 100 %). Clic en `Orders Table`. En el panel derecho, marcá **Pico de Latencia (+240 ms)**. El nodo pasa a degradado, la flecha entrante cambia y el nodo anterior muestra contrapresión.
2. En la misma tabla, marcá **Caída Total**. El nodo pasa a `OUTAGE` y el SLA del HUD baja.
3. Subí **Tráfico Entrada** hasta cerca de 2200 RPS. Los servicios cuya capacidad máxima está por debajo entran en `THROTTLED 429` sin marcar el checkbox. Seleccioná uno, subí **Capacidad Máx (RPS)** a 2500 y vuelve a verde.
4. Arrastrá **Amazon RDS** desde la paleta a una subred pública (verde). En **Ubicación AWS Detectada** aparece la alerta de Well-Architected. Soltalo en una subred privada (azul) y la alerta se va.
5. El icono naranja del encabezado **Servicios AWS Oficiales** oculta la paleta. A media altura del borde izquierdo del lienzo aparece una flecha. Esa flecha la vuelve a abrir. En la barra superior ya no está el botón Ocultar/Mostrar servicios.
6. El primer icono de la barra (**Nuevo / Limpiar lienzo**) deja el lienzo vacío. Arrastrá tres servicios (Por ejemplo: CloudFront, API Gateway, AWS Lambda), pulsá **Conectar** y uní dos de ellos. El tirador de la esquina inferior derecha de un contenedor lo redimensiona. **Ajustar** encoge los contenedores alrededor de los nodos. **Centrar** encuadra el dibujo debajo del cartel del caso.

## 4. Guardar, cargar y galería

**Guardar** escribe solo lo que está en pantalla. Un caso en Antes y el mismo caso en Después son dos registros si querés conservar los dos.

1. Con `?ws=demo`, caso 1 en **Antes**, pulsá **Guardar**. Nombre `Caso 1 (ANTES)`, sin marcar la casilla pública. El aviso dice `Guardado en DynamoDB y Local`.
2. Recargá la página. Si guardás de nuevo en la misma sesión, sin recargar, el segundo envío actualiza el mismo registro de DynamoDB aunque le cambies el nombre.
3. Pasá a **Después** y guardá `Caso 1 (DESPUES)` con la casilla pública marcada. El aviso dice `publicado en la galería`.
4. **Cargar** lista los dos, porque los dos están en el workspace `demo`. **Galería** lista el público y, debajo, dos ejemplos que viajan en la página: *Event-Driven Serverless Order Pipeline* y *Fintech 3-Tier*. Esos dos también aparecen en AWS aunque la tabla no los tenga. `GET /gallery` no los devuelve.
5. **Compartir** copia la URL con `?ws=demo`. Abrirla en incógnito no dibuja sola el diagrama guardado: el lienzo arranca en el caso 1. **Cargar**, con la API en marcha, sí trae los dos registros. Incógnito no ve la biblioteca del otro perfil.
6. Si la API está caída, el aviso dice `Solo en este navegador` y el error. **Cargar** cae a lo guardado en ese navegador. **Galería** muestra las dos plantillas comunitarias.

Para ver todos los workspaces locales, no uses la API. Un scan de la tabla local lista nombre, workspace y si es público:

```powershell
python -c @'
import boto3
t = boto3.resource("dynamodb", endpoint_url="http://127.0.0.1:8000", region_name="us-east-2", aws_access_key_id="local", aws_secret_access_key="local").Table("ResilienceTopologies")
items = t.scan(ProjectionExpression="workspaceId,#n,updatedAt,gsi1pk", ExpressionAttributeNames={"#n":"name"}).get("Items", [])
for i in sorted(items, key=lambda x: x.get("workspaceId") or ""):
    flag = "publica" if i.get("gsi1pk") == "PUBLIC" else "privada"
    print(i.get("workspaceId"), flag, i.get("updatedAt"), i.get("name"))
'@
```

Postman, contra `http://127.0.0.1:3000`, sirve para un workspace o para la galería, no para cruzar todos:

- `GET /topologies?ws=demo` con header `X-Workspace-Id: demo`
- `GET /gallery`

## 5. Diagnóstico

Pulsá **Diagnóstico Bedrock** con el caso 1 en **Antes**.

En local `env.local.json` deja `ANALYZE_MODE=stub`. La Lambda no llama a Nova Lite. El cartel dice `source: stub · Análisis local` y muestra la nota de análisis local. En las tarjetas tiene que aparecer el texto del 429 de `Orders Lambda`, no una tarjeta vacía. El diagnóstico no redibuja el caso Después.

Si apagás `sam local` y pulsá el botón, el panel igual muestra reglas locales y un aviso de que la API no responde. El cartel en ese caso es `source: fallback`.

## 6. Después de publicar

`sam deploy` no sube el HTML. Con los outputs del stack:

```powershell
aws s3 cp frontend/index.html s3://BUCKET/index.html --content-type "text/html; charset=utf-8"
aws cloudfront create-invalidation --distribution-id DIST --paths "/*"
```

`BUCKET` es `BucketName`. `DIST` es `DistributionId`. Esperá a que la invalidación diga `Completed`.

La página publicada nace apuntando a la HTTP API de Ohio. El enlace para un juez es:

`https://DISTRIBUCION.cloudfront.net/?ws=usuario-x`

`?api=` pisa el default del host. Hace falta si un despliegue crea otra HTTP API. Pegar la URL en la caja **API** dura solo esa sesión: al recargar vuelve al default según el dominio.

Con ese enlace:

1. La pastilla de API muestra el host de API Gateway, no `127.0.0.1`.
2. Repetí el caso 1, **Centrar**, ocultar y mostrar la paleta, y un guardado con la casilla pública.
3. **Cargar** con `ws=usuario-x` muestra ese registro. **Galería** lo muestra solo si quedó público, y siempre suma los dos ejemplos de la página. Una ventana privada con el mismo enlace no dibuja el diagrama sola: hay que abrirlo desde **Cargar** o **Galería**.
4. **Diagnóstico Bedrock**, con Nova Lite habilitado en **us-east-2**, debe mostrar la etiqueta verde `source: bedrock · Nova Lite`. Si el modelo no está habilitado, el panel no se rompe: dice `source: fallback` y un aviso con el código.
5. En la consola, región **us-east-2**, tabla `ResilienceTopologies`, **Explore table items**. Ahí están públicos y privados de todos los workspaces. `gsi1pk = PUBLIC` es la galería. El usuario `sam-deployer` no puede hacer ese scan.

Los logs de Lambda se borran a los 7 días. Los diagramas no. La tabla queda aunque se borre el stack.

## 7. Cierre antes de entregar

- [x] Los ocho casos pasan de Antes a Después como en la tabla.
- [x] **Centrar** deja el dibujo debajo del cartel del caso.
- [x] La paleta se oculta con el icono del panel y vuelve con la flecha del borde.
- [x] Un guardado privado aparece en **Cargar** y no en **Galería**. Uno público aparece en las dos.
- [x] Incógnito no restaura el lienzo desde la nube. **Cargar** sí, con la API correcta.
- [x] Local: el diagnóstico dice `source: stub` y la tarjeta del caso 1 Antes menciona el 429. No redibuja el lienzo.
- [x] Publicado: el enlace es la URL de CloudFront con `?ws=`. La pastilla de API muestra el host de API Gateway. El diagnóstico en Ohio dice `source: bedrock` o, si el modelo no está, `source: fallback` con aviso.
- [x] El repo no incluye `.aws-sam/`, `__pycache__/`, `*.pyc` ni `samconfig.toml`.
- [x] La consola del navegador no muestra errores en rojo al recorrer los ocho casos.
