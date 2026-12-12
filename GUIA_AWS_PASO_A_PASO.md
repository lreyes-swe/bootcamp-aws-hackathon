# ARPA, paso a paso

Esta guía explica qué hace cada pieza del proyecto y cómo probarla primero en tu computadora, sin gastar, y después en Ohio.

Todo el stack vive en **us-east-2 (Ohio)**. Si la consola o la terminal dicen Norte de Virginia (`us-east-1`), estás en otra región.

## Cómo se conectan las piezas

Abres el simulador en el navegador. En la nube, CloudFront te entrega el HTML que está guardado en un bucket de S3 privado. El dibujo llama a una API. Esa API despierta una de dos funciones Lambda: una guarda el dibujo en DynamoDB y la otra le pide una opinión a Bedrock. X-Ray y CloudWatch anotan lo que tardó y lo que falló. Budgets avisa si la cuenta se acerca a 5 USD. IAM es la lista de lo que cada uno de esos programas tiene permitido hacer.

```mermaid
flowchart TB
  user[Tu navegador]
  cf[CloudFront]
  s3[S3 privado]
  api[API Gateway HTTP]
  topo[Lambda de topologías]
  analyze[Lambda de análisis]
  ddb[DynamoDB]
  bedrock[Bedrock Nova Lite]
  user --> cf --> s3
  user --> api
  api --> topo --> ddb
  api --> analyze --> bedrock
```

### S3

Un bucket es un disco de objetos: archivos con un nombre, no un servidor. El bucket `arpa-frontend-<número de cuenta>` guarda `index.html`. Nadie puede abrirlo por una URL directa de S3. El acceso público está bloqueado, el cifrado es AES256 y hay versionado por si subes un HTML encima de otro. Una regla del bucket rechaza conexiones que no sean HTTPS.

### CloudFront

Es la puerta pública. El navegador pide `https://algo.cloudfront.net` y CloudFront busca el archivo en el bucket. El precio está limitado a Estados Unidos y Europa (`PriceClass_100`) para no pagar el resto del mundo en un hackathon. Después de subir un HTML nuevo hay que pedir una invalidación: si no, CloudFront puede seguir mostrando la copia vieja.

### OAC

Origin Access Control es el carnet con el que CloudFront entra al bucket. El bucket solo acepta lecturas si la petición viene de esa distribución concreta. Por eso el sitio es público y el bucket no.

### API Gateway HTTP

Es la URL de la API (`https://<id>.execute-api.us-east-2.amazonaws.com`). Recibe GET, POST, PUT y DELETE y los entrega a la Lambda que corresponda. CORS está abierto solo para `http://localhost:5500`, `http://127.0.0.1:5500` y el dominio `https://` de tu CloudFront. Por eso hay que servir el HTML en el puerto 5500 cuando pruebas en local: si lo abres como archivo (`file://`), el navegador bloquea la llamada.

Es una HTTP API, no una REST API. Alcanza para estas rutas y cuesta menos. No lleva un firewall WAF de AWS: el WAF que ves en el lienzo es un dibujo.

### Lambda

Una función es un programa que existe solo mientras atiende un pedido. Hay dos, en Python 3.12, arquitectura x86_64, sin un servidor encendido de fondo:

- `arpa-topologies` guarda, lista y borra arquitecturas. Solo puede hablar con la tabla y con su propio grupo de logs.
- `arpa-analyze` llama a Bedrock. No lee la tabla: el navegador le manda el grafo. Tarda como máximo 29 segundos, porque la HTTP API corta a los 30.

`Tracing: Active` enciende X-Ray en las dos.

### DynamoDB

Una tabla de ítems, no de filas fijas. La nuestra se llama `ResilienceTopologies` y cobra por lo que uses (capacidad bajo demanda). Cada arquitectura cuelga de `WORKSPACE#<id>`. Si la marcas pública, entra en el índice `PublicGalleryIndex` y aparece en la galería. El grafo no puede pasar de unos 300 KB.

### Bedrock

Es el servicio de modelos. Desde Ohio no se llama a Nova Lite con el id pelado `amazon.nova-lite-v1:0`. Se usa el inference profile **`us.amazon.nova-lite-v1:0`**, que puede completar la respuesta en alguna región de Estados Unidos. Por eso el rol de `arpa-analyze` tiene dos permisos de `bedrock:InvokeModel` y ningún otro:

- `arn:aws:bedrock:us-east-2:<tu cuenta>:inference-profile/us.amazon.nova-lite-v1:0`
- `arn:aws:bedrock:*::foundation-model/amazon.nova-lite-v1:0`

El segundo es el que evita un `AccessDeniedException` cuando el profile sale de Ohio un momento. La plantilla deja `ANALYZE_MODE=bedrock`. Si el modelo no está habilitado o el rol no alcanza, la función no devuelve un error opaco: responde con `source: "fallback"` y recomendaciones locales.

En tu computadora, [env.local.json](env.local.json) pisa ese modo a `stub`. Es el único lugar donde existe el stub. Así la prueba local no llama a Bedrock y no gasta.

### X-Ray

Sigue un pedido desde la API hasta la Lambda y, si aplica, hasta Bedrock o DynamoDB. En la consola ves dónde se fue el tiempo. El permiso de escribir trazas no se puede acotar a un ARN: AWS exige `*` para `xray:PutTraceSegments` y `xray:PutTelemetryRecords`.

### CloudWatch Logs

Cada Lambda escribe en su grupo `/aws/lambda/arpa-topologies` o `/aws/lambda/arpa-analyze`. La retención es de 7 días para que los logs no se acumulen sin fecha de borrado. Ahí aparece el código de error si Bedrock cae al fallback.

### Budgets

Un aviso de la cuenta, no del dibujo. Si al desplegar pones un correo en `BudgetEmail`, AWS crea un presupuesto mensual de 5 USD: avisa al 80 % del gasto real y al 100 % del gasto previsto. El correo no llega hasta que confirmas el mensaje que manda AWS. Si dejas el parámetro vacío, el presupuesto no se crea. Los primeros presupuestos de la cuenta entran en la capa gratuita; este es uno de ellos.

### IAM

IAM decide quién puede hacer qué. Hay tres identidades distintas:

- El usuario `sam-deployer` solo puede crear y borrar los recursos de este proyecto. Su lista está en [iam-deployer-policy.json](iam-deployer-policy.json). No puede invocar el modelo.
- El rol `arpa-topologies` solo toca la tabla y sus logs.
- El rol `arpa-analyze` solo invoca Nova Lite y escribe sus logs.

CloudFront, IAM y Budgets no llevan región dentro del ARN. El resto de la policy del deployer apunta a `us-east-2`. No hay una condición que obligue a todas las llamadas a Ohio, porque CloudFront, IAM y Budgets se romperían.

## Fase A — Probar en tu computadora

Hace falta Docker Desktop encendido, Python 3 y el SAM CLI. No hace falta una cuenta de AWS para guardar y leer dibujos. El análisis local responde `source: "stub"`.

Abre una terminal en la raíz del repo.

1. Levanta DynamoDB Local. El contenedor escucha en el puerto 8000 y guarda los datos en un volumen, así un reinicio no borra la tabla. Corre como root para poder crear ese archivo en Windows.

```powershell
docker compose -f docker-compose.local.yml up -d
```

2. Crea la tabla `ResilienceTopologies` y el índice de la galería. El script habla con `http://127.0.0.1:8000` y usa la región `us-east-2` solo como etiqueta: el motor es local.

```powershell
python scripts/init_local_db.py
```

Si la tabla ya existe, el script lo dice y termina.

3. Empaqueta las funciones. `sam build` lee [template.yaml](template.yaml), copia cada `app.py` a `.aws-sam/` y deja el proyecto listo para ejecutarse. Todavía no sube nada.

```powershell
sam build
```

4. Arranca la API en tu máquina, en el puerto 3000. En la plantilla `DYNAMODB_ENDPOINT` va vacío: eso, en la nube, significa DynamoDB de AWS. `--env-vars env.local.json` lo rellena con `http://host.docker.internal:8000`. Desde el contenedor de la Lambda, `localhost` sería ella misma, no DynamoDB. Por eso no se usa `127.0.0.1` ahí. La Lambda de análisis recibe `ANALYZE_MODE=stub`.

```powershell
sam local start-api --env-vars env.local.json
```

La primera vez descarga la imagen de Lambda. Cuando veas `Running on http://127.0.0.1:3000`, déjala abierta.

5. En otra terminal, sirve el HTML en el puerto 5500. Tiene que ser ese puerto: es el que la API acepta por CORS.

```powershell
python -m http.server 5500 --directory frontend
```

6. Abre `http://127.0.0.1:5500/?ws=demo`. El lienzo no está vacío: está el caso 1 en **Antes**, con `Orders Lambda` en 429. Cambia a **Después**: entra `Orders SQS + DLQ` y los mensajes perdidos bajan. **Guardar** escribe en DynamoDB Local. **Cargar** la trae de vuelta. **Diagnóstico Bedrock** no llama al modelo: el panel muestra `source: stub · Análisis local`.

Eso no crea recursos en AWS y no llama a Bedrock.

## Fase B — Subir a la nube

### 1. Secuencia IAM, antes de cualquier deploy

Este es el primer paso. No corras `sam build` ni `sam deploy` contra la cuenta hasta terminarlo.

1. En la consola de AWS abre **IAM**, luego **Políticas**, luego **Crear política**.
2. Elige la pestaña **JSON** y pega el contenido completo de [iam-deployer-policy.json](iam-deployer-policy.json).
3. Sigue hasta el nombre, por ejemplo `arpa-deployer`, y crea la política.
4. Crea el usuario programático **`sam-deployer`**. En permisos, adjúntale solo esa política. No le pongas `AdministratorAccess`.
5. Genera sus access keys.
6. En tu máquina:

```powershell
aws configure
```

Cuando pregunte, pega la access key, el secret, la región **`us-east-2`** y, si quieres, `json` como formato de salida. `aws configure` guarda esas credenciales para la CLI y para SAM. A partir de aquí los comandos pegan en Ohio, no en otra región que tuvieras de antes.

7. Recién ahora:

```powershell
sam build
sam deploy --guided
```

Qué responde el asistente:

- Stack name: `arpa`. Los roles quedan `arpa-topologies` y `arpa-analyze`, que es lo que la policy permite.
- AWS Region: `us-east-2`.
- Parameter `BudgetEmail`: tu correo. Si lo dejas vacío, no se crea el presupuesto.
- Confirm changes before deploy: sí.
- Allow SAM CLI IAM role: sí. SAM crea un rol propio para desplegar; además vas a confirmar capabilities.
- Disable rollback: no.
- Save arguments to configuration file: sí. Eso escribe `samconfig.toml`, que está en `.gitignore` porque nombra tu cuenta.

`sam deploy --guided` hace cuatro cosas visibles:

1. Si no existe, crea un bucket de artefactos llamado `aws-sam-cli-managed-default-...` en Ohio. Ahí sube el zip de las Lambdas. No es el bucket del sitio web.
2. Arma un changeset: la lista de lo que va a crear (tabla, funciones, API, bucket del frontend, CloudFront, roles, y el budget si pusiste correo).
3. Te muestra esa lista y espera el sí.
4. Ejecuta el changeset. Al final imprime los outputs: `ApiUrl`, `CloudFrontUrl`, `BucketName`, `DistributionId` y `TableName`.

Cuando pregunte por capabilities, acepta **`CAPABILITY_IAM`** y **`CAPABILITY_NAMED_IAM`**. La segunda hace falta porque los roles tienen nombre fijo.

El HTML todavía no está en el bucket. `sam deploy` sube código de Lambda, no la página. El siguiente comando copia el archivo. Cambia `BUCKET` por el output `BucketName`:

```powershell
aws s3 cp frontend/index.html s3://BUCKET/index.html
```

`aws s3 cp` sube un objeto. CloudFront puede seguir sirviendo la copia anterior, así que se invalida. Cambia `DIST` por `DistributionId`:

```powershell
aws cloudfront create-invalidation --distribution-id DIST --paths "/*"
```

Espera a que la invalidación diga `Completed`. Abre la página con la API en la query, sin barra final en `ApiUrl`:

`https://<CloudFrontUrl>/?api=<ApiUrl>&ws=jurado`

Si abrís solo `CloudFrontUrl`, el simulador sigue llamando a `http://127.0.0.1:3000`. Pegar `ApiUrl` en la caja de API también funciona, pero se pierde al recargar. Guardá una arquitectura. Tiene que aparecer en DynamoDB, en la consola, región Ohio, tabla `ResilienceTopologies`.

### 2. Verificar Amazon Nova Lite en us-east-2

1. Abre la consola de **Amazon Bedrock**.
2. Arriba a la derecha, la región tiene que ser **EE.UU. Este (Ohio)**, `us-east-2`. Si dice Norte de Virginia, cámbiala. Un permiso habilitado en Virginia no lo usa esta Lambda.
3. Entra a **Model access** (acceso a modelos) y comprueba que el inference profile **`us.amazon.nova-lite-v1:0`** figura habilitado. Si la consola muestra el nombre Amazon Nova Lite dentro de los perfiles de inferencia de EE. UU., es ese.
4. En el simulador, abierto con `?api=` apuntando a la `ApiUrl` de Ohio, pulsa **Diagnóstico Bedrock**.
5. El panel debe decir `source: bedrock · Nova Lite`. Eso significa que respondió Nova Lite.
6. Si todavía no habilitaste el modelo, la policy no alcanza o la región de la CLI no es Ohio, el botón no se rompe: dice `source: "fallback"` y un aviso con el código (por ejemplo `AccessDeniedException`). Las recomendaciones que ves son las reglas locales. Sirven para seguir el demo, y dejan claro que no vinieron del modelo.

En la Lambda `arpa-analyze`, configuración, variables de entorno, tienen que verse `ANALYZE_MODE=bedrock` y `BEDROCK_MODEL_ID=us.amazon.nova-lite-v1:0`. El stub no está en la plantilla.

### 3. Checklist de la consola

En Ohio, salvo CloudFront, IAM y Budgets, que son globales y se abren desde su propia pantalla:

- CloudFormation, stack `arpa`, estado `CREATE_COMPLETE`.
- S3, bucket `arpa-frontend-...`, acceso público bloqueado. No se puede abrir el HTML con la URL directa del bucket.
- CloudFront abre `index.html` por HTTPS.
- API Gateway, la HTTP API, tiene las rutas `/topologies`, `/topologies/{id}`, `/gallery` y `/analyze`.
- DynamoDB, tabla `ResilienceTopologies`, índice `PublicGalleryIndex`, capacidad bajo demanda.
- Lambda, X-Ray activo en las dos funciones.
- CloudWatch Logs, retención de 7 días en los dos grupos.
- El correo del budget está confirmado (revisa la bandeja de entrada; sin ese clic el aviso no sale).
- `arpa-analyze` tiene `ANALYZE_MODE=bedrock` y el model id `us.amazon.nova-lite-v1:0`.
- El rol `arpa-analyze` lista `bedrock:InvokeModel` solo en el inference profile de `us-east-2` y en el foundation model `arn:aws:bedrock:*::foundation-model/amazon.nova-lite-v1:0`.
- La policy de `sam-deployer` no es de administrador. Los ARN de Lambda, API Gateway, DynamoDB, logs y CloudFormation dicen `us-east-2`. Los de CloudFront, IAM y Budgets no llevan región.

## Checklist de entrega y regla de los 5 minutos

Para la plataforma del hackathon sube:

- El enlace al repositorio **público** en GitHub.
- La URL pública de CloudFront, con el simulador funcionando.
- El video demo.

**El video dura entre 4:00 y 4:30 minutos. Superar los 5:00 minutos descalifica.**
