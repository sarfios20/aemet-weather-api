# Arquitectura del servicio de datos meteorológicos

21 dic 2026 · David Häggström Pérez-Flecha

El servicio guarda en Postgres las medidas de las estaciones antárticas de
AEMET y las sirve por una API. Un proceso aparte, el sincronizador, consulta
AEMET cada cierto tiempo y guarda lo que falta. La API solo lee de Postgres.

```
AEMET → sincronizador (1) → Postgres → API (N réplicas) → clientes
```

El tráfico de los clientes nunca llega a AEMET. Si AEMET se cae, la API sigue
respondiendo con lo guardado.

Entregamos una fuente, la Antártida. El diseño admite más estaciones, otros
datasets de AEMET y otros proveedores.

## Lo que sabemos de la fuente

Medido el 2026-12-21. Detalle en `cadencia-aemet.md`.

- El endpoint devuelve una fila cada 10 minutos por estación, en UTC.
- AEMET lo actualiza una vez al año, según su documentación. El último dato es
  del 2026-03-13. El enunciado habla de varias veces al día.
- Un mes es el rango máximo por llamada. Tarda alrededor de 1 s.
- El límite es de 40 conexiones por minuto y usuario (FAQ de AEMET OpenData,
  punto 3.5). Cada descarga son dos peticiones. Suponemos que cuentan las dos,
  así que el tope son 20 descargas por minuto.
- Las estaciones con temperatura, presión y viento son `89064` (Juan Carlos I)
  y `89070` (Gabriel de Castilla). Los otros dos identificadores del endpoint,
  `89064R` y `89064RA`, son de radiación.
- No damos los datos por inmutables. AEMET ha descrito datos de sus campañas
  antárticas como provisionales, y cada fila trae un indicador de calidad.

## Postgres

El sincronizador escribe y la API lee. Son dos tablas, y todo el SQL está en
`store.py`.

| Tabla | Sincronizador | API |
|---|---|---|
| `observations` | Escribe | Lee para calcular las medias |
| `coverage` | Lee qué toca y apunta lo hecho | Lee si falta algo por cargar |

### `observations`

Una fila por medida, con el mayor detalle que da la fuente y sin agregar.

| Columna | Contenido |
|---|---|
| `provider`, `dataset` | De dónde sale, por ejemplo `aemet` y `antartida` |
| `station_id` | Identificador de la estación en su proveedor |
| `observed_at` | Instante de la medida, en UTC |
| `temperature`, `pressure`, `wind_speed` | °C, hPa y m/s. Admiten nulo |
| `raw` | La fila original completa, en JSONB |

La clave es `provider`, `dataset`, `station_id` y `observed_at`, y sirve de
índice para leer una estación entre dos fechas. `raw` permite añadir otro campo
sin volver a descargar el histórico.

### `coverage`

Una fila por ventana consultada: la fuente, la estación, el inicio y el fin,
cuándo se consultó por última vez y si estaba completa. Con ella el
sincronizador sabe qué falta, y la API distingue «AEMET no tiene datos» de
«todavía no lo hemos cargado».

### Guardar una ventana

Va todo en una transacción. Si algo falla no se guarda nada de esa ventana, y
quien consulte mientras tanto ve la de antes o la de después.

| Medida | Qué se hace |
|---|---|
| Nueva | Se inserta |
| Igual que la guardada | No se toca |
| Distinta | Se sustituye y se registra en el log |
| La teníamos y AEMET ya no la manda | Se conserva y se registra en el log. No sabemos si la ha retirado o si la respuesta vino incompleta |

Al final se apunta la ventana en `coverage`.

## Sincronizador

Es el único que llama a AEMET y el único que escribe en Postgres. Es un programa
que hace una pasada y termina. En Azure lo arranca cada día un job programado;
en local, Docker Compose lo ejecuta una vez al arrancar.

### Una pasada

`sync.py` llama a los demás. La fuente y Postgres no se conocen.

```
sync.py → store.py             1. qué hay consultado
sync.py → aemet_antartida.py   2. con eso, qué ventanas tocan
por cada ventana:
  sync.py → aemet_antartida.py → AEMET      3. descargar y traducir
  sync.py → store.py → Postgres             4. guardar filas y cobertura
```

La cobertura se lee una vez, al empezar la pasada.

### Código

| Fichero | Su trabajo |
|---|---|
| `sync.py` | Dirigir la pasada: lock, orden, ritmo, reintentos y logs |
| `sources/aemet_antartida.py` | Saber de AEMET: qué ventanas tocan, cómo se piden y cómo se traducen |
| `store.py` | Guardar en Postgres. Es el mismo fichero que usa la API |

Una fuente implementa dos funciones:

- `pending(coverage, now)` devuelve la lista de ventanas por descargar. Solo
  calcula: no llama a AEMET ni a Postgres.
- `fetch(window)` pide esa ventana y devuelve las observaciones en nuestro
  formato.

`sync.py` recorre la lista sin saber si las ventanas son meses, días u horas.
En qué trozos se pide, desde cuándo, cuándo está completo un trozo y cada cuánto
se vuelve a mirar son cosa de la fuente.

### La Antártida

Una ventana es una estación y un mes en UTC. Se carga desde enero de 2024 y se
empieza por lo más reciente. La lista de meses se calcula, desde esa fecha hasta
el mes actual, y se compara con la cobertura:

| Mes | Se vuelve a consultar |
|---|---|
| Sin consultar | En la siguiente pasada |
| Incompleto o vacío | Al día siguiente |
| Completo | A los 7 días, por si AEMET corrige algo |

Un mes está completo si ha terminado y tiene una fila por cada 10 minutos: enero
son 4.464. En la primera carga no hay cobertura y tocan todos. Con los datos de
hoy son unas 28 descargas al día.

Cumplido el plazo no se borra nada: la API sirve lo guardado hasta que llega
algo nuevo. Los plazos son configuración de cada fuente.

### Sin cola

La lista de pendientes vive en memoria. Las observaciones y su cobertura se
guardan en la misma transacción. Si el proceso muere a medias, al arrancar
vuelve a calcular la lista y sigue por donde iba.

### Una sola instancia

El sincronizador toma un advisory lock de Postgres al arrancar. Si otra pasada
ya lo tiene, lo registra en el log y termina sin hacer nada. Escribe por la misma conexión que tiene el lock: si la pierde,
no puede guardar. Necesita conexión directa, sin PgBouncer en modo transacción.

### Fallos de AEMET

Un fallo nunca borra ni pisa lo guardado.

| Fallo | Qué hace |
|---|---|
| Timeout, error de red, 5xx o JSON inválido | Reintenta con espera creciente y aleatoria. Tras varios intentos deja la ventana para la siguiente pasada |
| 429 | Pausa todas las llamadas a ese proveedor |
| 401 o 403 | Registra un error grave y termina con error: la clave no vale. Azure lo reintenta un número limitado de veces y después espera al día siguiente |
| «No hay datos» (HTTP 200 con `estado` 404) | No es un fallo. Guarda la ventana como vacía |

## API

Un endpoint en FastAPI con `start`, `end`, `station`, `aggregation` y `fields`,
los parámetros del enunciado. Lee de Postgres: no llama a AEMET ni escribe nada.

El origen del dato se guarda en Postgres, pero la API no lo muestra ni deja
elegirlo. Cómo se elige la fuente cuando haya más de una queda sin decidir.

1. Valida los parámetros. Si algo falla, responde `422`.
2. Pasa las fechas a UTC. Sin offset son hora de Madrid.
3. Lee de Postgres y agrega.
4. Responde con las fechas en hora de Madrid, con offset. Indica qué parte del
   rango falta por cargar, hasta cuándo hay datos y cuándo se consultó AEMET por
   última vez.

| Caso | Respuesta |
|---|---|
| Estación desconocida | `422` con las disponibles |
| `aggregation=none` con más de un mes | `422`: un año son unas 52.000 filas por estación |
| Falta por cargar una parte del rango | `200` con lo que hay, y lo que falta |
| Falta por cargar todo el rango | `503` con `Retry-After` |
| AEMET no tiene datos en ese rango | `200` |

### Código

```
cliente → api.py → query.py → store.py → Postgres
cliente ← api.py ←──────────── store.py ←
```

| Fichero | Su trabajo |
|---|---|
| `api.py` | Hablar con el cliente: parámetros, errores y JSON |
| `query.py` | Decidir si lo que piden es válido y pasar las fechas a UTC |
| `store.py` | Hablar con Postgres: leer, agregar y consultar la cobertura |
| `datasets.py` | La lista de estaciones que tenemos |
| `config.py` | Los ajustes, como la conexión a la base o el rango máximo |

`query.py` devuelve una consulta inmutable y ya válida, y nadie vuelve a
validarla después. `api.py` no sabe de SQL y `store.py` no sabe de HTTP. La API
no importa el código que llama a AEMET.

### Agregación

Se hace en Postgres. Para la media mensual de un año, la base devuelve 12 filas
y la API no carga 52.000 en memoria.

Los tramos siguen la hora de Madrid: un día puede durar 23, 24 o 25 horas, y la
hora repetida de octubre son dos tramos con distinto offset. La media ignora los
nulos. El resultado no depende de la zona horaria del servidor.

## Despliegue

En local, Docker Compose levanta Postgres, ejecuta el sincronizador y arranca la
API. La entrega se despliega además en Azure:

| Pieza | Dónde |
|---|---|
| API | Container App con varias réplicas. Un health check reinicia la que falle |
| Sincronizador | Job programado de Container Apps, una vez al día |
| Postgres | Azure Database for PostgreSQL |
| Front | Una web pequeña que solo llama a la API |
| Tráfico sintético | Un programa aparte que llama a la API como un cliente más |

La API y el sincronizador salen de la misma imagen Docker. Solo cambia el
comando de arranque.

El job corta la pasada si supera el tiempo máximo y la reintenta si falla.
Repetirla no hace daño, porque solo pide lo que falta. Los reintentos no
arreglan una clave que no vale ni una caída larga de AEMET: para eso hace falta
una alerta.

## Observabilidad

Todo sale de los logs. La API y el sincronizador escriben líneas JSON, Azure
Monitor las recoge, y sobre ellas se hacen los paneles y las alertas. En local
se leen los logs directamente.

| Pregunta | Qué se mide | Alerta |
|---|---|---|
| ¿Funciona la API? | Peticiones, errores y latencia | Muchos errores 5xx durante unos minutos |
| ¿Están al día los datos? | Última pasada buena, ventanas descargadas y fallidas | Dos días sin una pasada buena, o la clave no vale |
| ¿Protegemos a AEMET? | Llamadas a AEMET y peticiones de clientes, en la misma gráfica | Ninguna |

Qué se registra:

- Logs en JSON por la salida estándar. La clave de AEMET no aparece nunca.
  - **Petición:** `request_id`, parámetros, código, duración, filas devueltas y
    si faltaba algo por cargar.
  - **Pasada del sincronizador:** inicio, fin, si terminó bien, ventanas
    pendientes, descargadas y fallidas.
  - **Descarga:** fuente, estación, ventana, código, duración, intento y filas.
  - **Corrección:** si AEMET cambia o deja de mandar medidas ya guardadas, una
    línea por ventana con cuántas filas son y un ejemplo. En los cambios, con el
    valor anterior y el nuevo.
- `/health/live`: el proceso está vivo.
- `/health/ready`: Postgres responde. No mira AEMET, porque la API funciona sin
  ella.

## Tests

La hora actual siempre entra como parámetro.

| Qué | Con qué |
|---|---|
| Ejemplos de cambio de hora del enunciado, nulos y tramos | Postgres real |
| El mismo resultado con el servidor en UTC, Madrid y Tokio | Postgres real |
| Qué ventanas están pendientes | Función pura |
| Traducción de AEMET y cada tipo de fallo | HTTP simulado con respuestas reales grabadas |
| Caída a medias: ni datos sin cobertura ni cobertura sin datos | Postgres real |
| Peticiones a la API con AEMET caída | API y Postgres reales |

Los cambios de hora de 2026 se prueban con datos inventados, porque AEMET no
tiene esas fechas. No se llama a la AEMET real en los tests automáticos.

## Cómo crece

| Si crece | Qué se hace |
|---|---|
| El tráfico | Más réplicas de la API |
| Las estaciones de una fuente | Configuración |
| Las fuentes | Otra implementación de las dos funciones |
| Los proveedores | Lo mismo, con su clave y su límite. Un sincronizador por proveedor si uno solo no da abasto |
| El volumen | Partir la tabla de observaciones por fechas |

Hemos comprobado que otras dos fuentes de AEMET caben en la misma interfaz:

| Fuente | Resolución | Histórico | Una ventana |
|---|---|---|---|
| Convencional | 1 h | Solo las últimas 12 h | Todas las estaciones, lo último |
| Climatología diaria | 1 día | Décadas | Todas las estaciones, 15 días |

La climatología diaria no da la presión media, solo la máxima y la mínima. Ahí
`pressure` sería nulo.

Las previsiones no caben en la tabla de observaciones. Tienen dos fechas, cuándo
se hicieron y para cuándo son, y necesitan otra tabla.

## Decisiones

| Opción | Decisión | Motivo |
|---|---|---|
| Pedir a AEMET lo que falte durante la petición | Descartada | Ata la respuesta a AEMET y obliga a coordinar el límite entre réplicas. Tendría sentido en una fuente enorme de la que casi nadie pide nada |
| Cola de trabajos con lease, heartbeat y fencing token | Descartada | Solo hay un consumidor y la lista se recalcula. Haría falta con varios procesos repartiéndose descargas, o con encargos que no salgan de los datos |
| SQLite | Descartada | Es un fichero local y no admite varias réplicas |
| Caché en la API | Descartada | Postgres ya es nuestra copia de AEMET. Se revisa si al medir la agregación sale lenta |
| Sincronizador siempre encendido que duerme entre pasadas | Descartada | Obliga a distinguir si duerme o se ha colgado, y a tenerlo encendido todo el día |
| Azure Functions para el sincronizador | Descartada | Pide adaptar el código y otro entorno en local. El job usa la misma imagen que la API |
| OpenTelemetry con Application Insights | Más adelante | Da métricas casi al momento y trazas, a cambio de más dependencias. Compensa con más servicios que seguir o con tanto tráfico que guardar una línea por petición salga caro |

Lo que perdemos: solo se sirve lo que está configurado para cargarse, y en el
primer arranque hay que esperar unos minutos a tener todo el histórico.

## Abierto

- Front y tráfico sintético: qué enseñan y cómo se hacen.
- Quién puede entrar en la API desplegada y si hay límite por cliente.
- Si un tramo sin ninguna fila sale con nulos o no sale.
- Si `end` está incluido en el rango.
- Qué responder cuando piden fechas anteriores a enero de 2024.
