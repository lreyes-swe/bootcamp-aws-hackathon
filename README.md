# ARPA

Análisis de Resiliencia y Propagación de Afectaciones. Es un gemelo digital para ensayar, antes de tocar una cuenta, qué le pasa a una arquitectura de AWS cuando se le inyecta un fallo.

El navegador dibuja la topología, mueve partículas de tráfico y recalcula tres números: SLA, latencia p99 y mensajes perdidos. La API guarda ese dibujo en DynamoDB y, en la nube, pide una lectura al Well-Architected Framework vía Amazon Nova Lite.

Región de todo el proyecto: **us-east-2 (Ohio)**.

```mermaid
flowchart TB
  subgraph usuario [Capa de usuario]
    browser["Navegador SPA<br/>simulador y partículas"]
  end

  subgraph entrega [Entrega]
    cf[CloudFront HTTPS]
    oac[Origin Access Control]
    s3["S3 privado<br/>index.html"]
  end

  subgraph backend [Backend]
    api["API Gateway HTTP<br/>CORS"]
    topo["Lambda arpa-topologies<br/>CRUD y galería"]
    analyze["Lambda arpa-analyze<br/>Nova Lite, stub o fallback"]
  end

  subgraph datos [Datos y diagnóstico]
    ddb["DynamoDB ResilienceTopologies<br/>pk WORKSPACE#id · sk TOPOLOGY#uuid"]
    bedrock["Bedrock<br/>us.amazon.nova-lite-v1:0"]
    obs["X-Ray y CloudWatch<br/>Tracing Active"]
  end

  browser -->|"1. Carga la página"| cf
  cf --> oac --> s3
  browser -->|"2. X-Workspace-Id o ?ws="| api
  api -->|GET POST PUT DELETE /topologies y /gallery| topo
  api -->|POST /analyze| analyze
  topo -->|Lee y guarda el grafo| ddb
  analyze -->|Converse| bedrock
  topo -.-> obs
  analyze -.-> obs
```

En la laptop el mismo navegador habla con `http://127.0.0.1:3000`. Esa Lambda, dentro de Docker, llega a DynamoDB Local por `http://host.docker.internal:8000`. El archivo [env.local.json](env.local.json) fuerza `ANALYZE_MODE=stub`, así esa prueba no llama a Bedrock.

## Qué hay en el repo

| Ruta | Para qué |
| --- | --- |
| [frontend/index.html](frontend/index.html) | Simulador de una sola página |
| [backend/topologies/app.py](backend/topologies/app.py) | CRUD y galería |
| [backend/analyze/app.py](backend/analyze/app.py) | Análisis Nova Lite, con stub y fallback |
| [template.yaml](template.yaml) | Stack SAM |
| [iam-deployer-policy.json](iam-deployer-policy.json) | Permisos mínimos de quien despliega |
| [docker-compose.local.yml](docker-compose.local.yml) | DynamoDB Local en el puerto 8000 |
| [env.local.json](env.local.json) | Variables solo para `sam local` |
| [scripts/init_local_db.py](scripts/init_local_db.py) | Crea la tabla y el índice locales |
| [GUIA_AWS_PASO_A_PASO.md](GUIA_AWS_PASO_A_PASO.md) | Recorrido para quien está empezando en AWS |

## API

Base local: `http://127.0.0.1:3000`. En la nube, el output `ApiUrl`.

El workspace viaja en el header `X-Workspace-Id` o en `?ws=`. Solo letras, números, guion y guion bajo, hasta 64 caracteres. Quien conoce el id puede leer y escribir ese workspace.

| Método | Ruta | Qué hace |
| --- | --- | --- |
| GET | `/topologies` | Lista las arquitecturas del workspace, con el grafo |
| POST | `/topologies` | Crea una. Cuerpo: `name`, `public`, `graph` |
| GET | `/topologies/{id}` | Lee una |
| PUT | `/topologies/{id}` | Reemplaza una |
| DELETE | `/topologies/{id}` | La borra |
| GET | `/gallery` | Hasta 20 arquitecturas públicas, de cualquier workspace |
| POST | `/analyze` | Recomendaciones. Cuerpo: `{ "graph": { ... } }` |

En el simulador, la galería suma dos ejemplos que viajan en la página: *Event-Driven Serverless Order Pipeline* y *Fintech 3-Tier*. Aparecen también en AWS. No están en DynamoDB y `GET /gallery` no los devuelve.

`graph` es un objeto con `containers`, `nodes` y `edges`. El texto JSON no puede pasar de 300 KB.

`/analyze` responde siempre 200 si el grafo es válido:

- `source: "bedrock"` cuando Nova Lite contestó. Si el modelo devolvió prosa en vez de JSON, viene en `text`.
- `source: "stub"` solo cuando [env.local.json](env.local.json) fija `ANALYZE_MODE=stub`.
- `source: "fallback"` si en la nube Bedrock falla. Trae `warning` y las mismas reglas locales, para que el demo no se caiga.

Errores de verdad: 400 si falta el workspace o el JSON, 404 si esa arquitectura no está en el workspace, 413 si el grafo no entra.

## Datos

Tabla `ResilienceTopologies`, capacidad bajo demanda.

- `pk`: `WORKSPACE#<id>`
- `sk`: `TOPOLOGY#<uuid>`
- `graphJson`: el grafo serializado
- `gsi1pk` / `gsi1sk`: solo si es pública (`PUBLIC` y la fecha). El índice `PublicGalleryIndex` es disperso: lo privado no aparece.

## Métricas y propagación

Las tres cifras salen de las partículas de los últimos 5 segundos, no de un salto al cambiar el interruptor.

- **SLA:** partículas de tráfico que llegan bien, dividido por las emitidas.
- **Latencia p99:** percentil 99 del tiempo de viaje simulado. Sube con latencia, hilos agotados, 429, bloqueo de RDS, NAT caído, AZ caída y corte de Direct Connect.
- **Mensajes perdidos:** partículas que mueren por una poison pill sin DLQ, o por pérdida en SNS. Un 403 no suma aquí.

Reglas que mueven esas cifras:

- Poison pill en SQS sin una arista hacia un nodo con `role: "dlq"`: el mensaje se pierde.
- Con DLQ, la poison pill sale del flujo y el SLA se recupera.
- 429, bloqueo RDS, NAT, AZ y Direct Connect degradan o cortan el camino, sin contar como mensaje de cola perdido.
- 403 de IAM rechaza la llamada. Baja el SLA y no incrementa mensajes perdidos.
- WAF descarta una parte en el borde. Tampoco es un mensaje perdido.
- Una arista `kind: "signal"` (CloudWatch hacia SNS) se anima y no entra en el SLA.

## Ocho escenarios

El selector rearma el lienzo. **Antes** y **Después** son los dos dibujos de cada caso. Guardar escribe solo el que está en pantalla.

1. Síncrono contra SQS + DLQ. Antes, `Orders Lambda` responde 429. Después, la cola con DLQ absorbe el pico y CloudWatch observa.
2. Una sola AZ contra dos. Antes caen el ALB y el RDS de `us-east-2a`. Después el tráfico se reparte y queda un RDS en espera.
3. Lambda sin 429 contra una ráfaga que responde 429. Después la alarma de CloudWatch llega a SNS.
4. Direct Connect hacia Oracle. Después se corta el enlace y la base se bloquea.
5. El fallo de RDS ya está en los dos lados. Después la alarma de CloudWatch llega a SNS.
6. El cliente entra directo al ALB. Después aparecen Route 53, WAF e IAM con 403.
7. Reintentos contra una base saturada. Después ElastiCache y un circuit breaker cortan la avalancha.
8. Caída de `us-east-2`. Después Route 53 conmuta a la región DR `us-east-1`.

Si ese workspace no tiene nada en `localStorage` (`arpa:<ws>`), abre el escenario 1. Abierta desde `*.cloudfront.net`, la API por defecto es la HTTP API de Ohio. Abierta en `127.0.0.1` o `localhost`, es `http://127.0.0.1:3000`. `?api=` pisa ese default si un despliegue crea otra HTTP API. Pegar la URL en la caja de API dura solo esa sesión.

## Decisiones

- **HTTP API, no REST.** El demo no necesita WAF real, API keys ni caché. HTTP API cuesta menos y ya trae CORS. El ícono WAF del lienzo no crea un WebACL.
- **Dos Lambdas en On-Demand, Python 3.12, x86_64.** Web Functions son solo Node.js. On-Demand encaja con un demo que pasa casi todo el tiempo quieto. x86_64 evita pelear con la emulación ARM de `sam local` en Windows. No hay SnapStart ni concurrencia provisionada: en Python se pagan aunque nadie llame.
- **Ohio y el profile `us.amazon.nova-lite-v1:0`.** En us-east-2 Nova Lite se invoca con el inference profile de EE. UU., no con el id pelado del modelo. El rol `arpa-analyze` puede hacer `bedrock:InvokeModel` solo sobre `arn:aws:bedrock:us-east-2:<cuenta>:inference-profile/us.amazon.nova-lite-v1:0` y sobre `arn:aws:bedrock:*::foundation-model/amazon.nova-lite-v1:0`. El segundo evita el `AccessDeniedException` cuando el profile entrega la inferencia en otra región de EE. UU.
- **Stub solo en local.** [template.yaml](template.yaml) nace con `ANALYZE_MODE=bedrock`. Si Bedrock falla, la Lambda responde 200 con `source: "fallback"`.
- **Roles con nombre fijo** (`arpa-topologies`, `arpa-analyze`) para que la policy del deployer no use `role/*`. X-Ray no acepta un ARN de recurso: `xray:PutTraceSegments` y `xray:PutTelemetryRecords` van sobre `*`. CloudFront tampoco deja acotar `CreateDistribution` ni `CreateOriginAccessControl`: en la policy del deployer esas dos acciones van sobre `*`, y el resto de CloudFront sí va sobre la distribución o el OAC. `ListStacks`, `ValidateTemplate` y `GetTemplateSummary` tampoco aceptan un stack concreto.
- **Sin login.** El aislamiento es el workspace. Sirve para el hackathon. No sirve para producción.
- **Iconos dibujados en el HTML**, con la paleta de Architecture Icons. No redistribuimos el paquete oficial.

## Alcance

El lienzo dibuja Route 53, CloudFront, WAF, ALB, API Gateway, IAM, Direct Connect, Lambda, ECS, EC2, SQS, SNS, EventBridge, CloudWatch, RDS, DynamoDB, ElastiCache, S3 y Oracle on-premise, dentro de Global Edge, Región, VPC, AZ, subredes públicas y privadas, y una zona on-premise o DR.

El stack crea otra cosa: S3 privado, CloudFront con OAC, API Gateway HTTP, dos Lambdas, DynamoDB, X-Ray, logs de 7 días, un budget de 5 USD y los dos roles. No crea un WAF de verdad, ni Direct Connect, ni una VPC para las Lambdas, ni Cognito, ni un dominio propio, ni varias regiones.

## Seguridad antes de desplegar

Primer paso, antes de `sam build` o `sam deploy`. En la consola: **IAM, Políticas, Crear política, JSON**. Pega [iam-deployer-policy.json](iam-deployer-policy.json) y guarda la política. El editor subraya `apigateway:TagResource` y `apigateway:UntagResource`. Guárdalas igual: API Gateway v2 las usa al crear el stage. Crea el usuario programático `sam-deployer`, adjúntale solo esa política y genera sus access keys. En la máquina, `aws configure --profile sam-deployer` con esas keys, la región **`us-east-2`** y el formato de salida que prefieras. Recién entonces:

```powershell
sam build
sam deploy --guided --profile sam-deployer
```

En el asistente: stack `arpa`, región `us-east-2`, tu correo en `BudgetEmail`, y confirma el changeset. SAM guarda solo `CAPABILITY_IAM`. Hay que agregar `CAPABILITY_NAMED_IAM` en `samconfig.toml`, porque los roles tienen nombre fijo. El detalle de cada comando está en [GUIA_AWS_PASO_A_PASO.md](GUIA_AWS_PASO_A_PASO.md).

## Verificar Nova Lite en Ohio

Abre Amazon Bedrock y confirma que la URL es de `us-east-2`. En **Modelos**, la ficha Nova Lite muestra `amazon.nova-lite-v1:0`. La Lambda usa el perfil `us.amazon.nova-lite-v1:0`. No hay una página de acceso a modelos que habilitar. Mirarlo en Norte de Virginia no alcanza: la Lambda vive en Ohio.

En el simulador, **Diagnóstico Bedrock** debe mostrar `source: bedrock · Nova Lite`. Si el modelo no está habilitado, la clave no sirve o el rol rechaza la llamada, el mismo botón responde igual y muestra `source: fallback` más el aviso. El jurado ve recomendaciones, y el panel deja claro que no salieron de Nova Lite. En local, con `ANALYZE_MODE=stub`, el cartel es `source: stub · Análisis local`.

## Checklist de entrega y regla de los 5 minutos

Para subir a la plataforma del hackathon hacen falta:

- El enlace al repositorio **público** en GitHub.
- La URL pública de CloudFront: `https://<distribución>.cloudfront.net/?ws=jurado`. Desde ese dominio la API por defecto es la de Ohio. En `127.0.0.1` el default es `http://127.0.0.1:3000`. `?api=` solo hace falta si un despliegue crea otra API.
- El video demo.

**El video dura entre 4:00 y 4:30 minutos. Superar los 5:00 minutos descalifica.**
