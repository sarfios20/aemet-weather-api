# Arquitectura del servicio de datos meteorológicos (AEMET)

20 dic 2026 · @David Häggström Pérez-Flecha

## Contexto y objetivos

El servicio expone datos históricos de las estaciones antárticas de AEMET a equipos internos, traders incluidos, sin sobrecargar la API de AEMET. Los consumidores harán muchas peticiones repetidas al día, mientras AEMET publica datos nuevos aproximadamente cada hora, con un retraso de alrededor de 1 h.

Objetivos de diseño:

- **Disponibilidad**: responder aunque AEMET esté lenta, limitada o caída.
- **Protección de la fuente**: el número de llamadas a AEMET depende de los datos que cambian, no del tráfico de clientes.
- **Corrección temporal**: agregación en Europe/Madrid, correcta en los días de cambio de hora e independiente de la zona horaria del servidor.
- **Escalabilidad**: la API crece en horizontal sin multiplicar la carga sobre AEMET.

## Visión general

El sistema tiene tres piezas propias (API, ingesta y Postgres) y una externa, AEMET. La regla de fondo: la ingesta es lo único que habla con AEMET y lo único que escribe datos; la API solo lee y encola.

*Diagram: Solo la ingesta habla con AEMET; la API lee y encola en Postgres (arquitectura · 4 componentes, Postgres en el centro)*

Postgres\
Traders y equipos · peticiones repetidas\
API (FastAPI) · N réplicas, sin estado · valida, trocea, agrega · espera NOTIFY o timeout\
Observaciones · crudas, cada 10 min, UTC\
Cobertura y frescura · fetched\_at, stale\_after\
Estado de publicación · último fhora por estación\
Cola de trabajos · 1 trabajo activo por trozo\
Ingesta (worker) · 1 instancia, lease y token · rate limit y backoff · circuit breaker\
AEMET · rate limit fijo\
HTTP\
lee\
encola\
NOTIFY\
escribe\
reclama\
descarga

La API y la ingesta no se comunican directamente: todo pasa por Postgres, que guarda los datos, su frescura, el estado de publicación y la cola. Así la API escala en horizontal mientras las llamadas a AEMET dependen solo de los datos que caducan.

## Flujo de una petición

Cada petición se resuelve por trozos de estación + día UTC. La mayoría se sirve solo desde la DB; la ingesta solo interviene para los trozos caducados o ausentes.

1. **Validar** `start < end`, rango máximo, estaciones conocidas, `fields` y `aggregation`. Si falla: `422`.
2. **Normalizar**: `start` y `end` sin offset se interpretan en Europe/Madrid y se pasan a UTC. Los nombres de estación se traducen a identificadores de AEMET.
3. **Trocear** el rango en trozos de estación + día UTC. El troceo en UTC no se ve afectado por el cambio de hora.
4. **Comprobar la frescura de cada trozo**, todos a la vez:
   - Fresco: se usa.
   - Caducado o ausente: se pide a la ingesta a través de su cliente y se espera el aviso de terminado o el timeout.
   - Si la renovación falla o se agota el timeout: se usa el dato guardado, marcado como antiguo.
5. **Trozos sin ningún dato**: si no hay nada que servir, `503` con `Retry-After`. Si faltan solo algunos, respuesta parcial que los indica.
6. **Leer de la DB** las observaciones del rango exacto y solo los campos pedidos.
7. **Agregar** en Europe/Madrid por estación y cubo (hora, día o mes). El DST solo se trata aquí.
8. **Responder** con los datos y los metadatos de frescura: `fetched_at`, último `datetime` disponible, marca de dato antiguo y trozos que faltan.
9. **Registrar un resumen**: trozos frescos, renovados, antiguos y ausentes, y el tiempo total.

La API deja de esperar a la ingesta por dos motivos: el trabajo termina (bien o mal), lo que detecta por `NOTIFY` o por la comprobación periódica de respaldo, o se agota su propio timeout. Si la espera estimada (trozos por delante ÷ ritmo de AEMET) ya supera el timeout, responde al momento sin esperar.

## Política de frescura

La DB no es una caché: es la copia persistente de AEMET. La política de frescura solo decide cuándo volver a descargar un trozo, porque hay datos nuevos o porque pueden haberse corregido. AEMET es la fuente de verdad: los datos no se validan, se sustituyen por su última versión.

| Trozo | Cuándo caduca | Motivo |
| --- | --- | --- |
| Hoy y ayer | En la próxima publicación esperada, menos un margen | AEMET publica cada hora aproximadamente, con 1 h de retraso; ayer se incluye por los datos que llegan pasada la medianoche |
| De 2 a 30 días | 1 día después de descargarse | Ya no llegan datos nuevos, pero pueden corregirse |
| Más de 30 días | Estable, con revalidación larga | Se ajusta con el log de correcciones detectadas |
| Vacío o con huecos y antiguo | Revalidación semanal | Puede ser una caída real o datos que llegaron tarde |
| Fechas futuras | No se piden a AEMET | El `end` se recorta a la hora actual |

**TTL ligado a la publicación esperada** (hoy y ayer):

1. Al descargar, si el `fhora` más reciente es posterior al guardado, se registra `last_publish_detected_at`.
2. `stale_after = last_publish_detected_at + intervalo esperado (1 h) − margen`.
3. Si el TTL vence y la descarga no trae nada nuevo, se entra en la ventana de espera: TTL de 5 min hasta que lleguen datos.
4. Si el retraso supera 2 h, TTL de 15-30 min y aviso en el log.

Si AEMET publica siempre al mismo minuto de cada hora, el TTL se simplifica a «hasta la próxima hh:mm más un margen», sin estado.

**Al renovar**: si los datos no cambian, solo se actualiza `fetched_at`. Si cambian, se actualizan las filas y se registra la corrección en el log.

Toda la lógica vive en una función pura, `stale_after_for(chunk, now, publication_state)`, con los umbrales en la configuración. El resto del código solo compara `now > stale_after`. El dato más reciente tendrá de 1 a 2 h de antigüedad: es una propiedad de la fuente, no del servicio.

## Cola de ingesta en Postgres

La cola es una tabla de Postgres: cada fila es un encargo de «renovar el trozo X». La propia DB garantiza la deduplicación y la atomicidad, sin infraestructura adicional. No hay comunicación directa entre la API y la ingesta: la API usa un cliente de la ingesta (`request_chunks`, `wait_for`) cuyo transporte actual es esta tabla. Cambiar a HTTP o a Service Bus no afectaría a la API.

**Estados**: pendiente → en curso → hecho o fallido. Cada trabajo guarda los intentos, un «no antes de» y su lease.

**Encolar (API)**

- Regla de deduplicación: como mucho un trabajo activo (pendiente o en curso) por trozo, impuesta por un índice único parcial. Si dos réplicas encolan el mismo trozo, una lo crea y ambas esperan ese trabajo. Esto es el coalescing.
- Al terminar el trabajo, la regla deja de aplicarse y el trozo puede volver a encolarse.

**Reclamar (worker)**

- El worker toma el trabajo disponible más prioritario y lo pasa a «en curso» de forma atómica, sin que dos workers puedan coger el mismo (`FOR UPDATE SKIP LOCKED`).
- Son trabajos disponibles los pendientes y los en curso con el lease caducado. Así el propio worker recupera los trabajos abandonados, sin un componente aparte.

**Procesar**

1. Volver a comprobar la frescura del trozo. Si otro trabajo lo acaba de renovar, se marca como hecho sin llamar a AEMET. Esto elimina las carreras entre la decisión de la API y la ejecución del worker.
2. Descargar de AEMET aplicando el rate limit (el worker es el único cliente de AEMET).
3. Guardar los datos y marcar el trabajo como hecho en la misma transacción.
4. Avisar con `NOTIFY`, tanto si termina bien como si falla.

**Lease y token**

- El lease solo existe mientras el trabajo está en curso y el worker lo renueva periódicamente (heartbeat). Dura un poco más que el procesamiento de un trozo, igual para cualquier trozo.
- Al recuperar un trabajo con el lease caducado, se suma un intento. Tras N intentos pasa a fallido, lo que evita el bucle de un *poison job*.
- Cada reclamación asigna un token nuevo (*fencing token*). Un worker que despierta tras quedarse colgado no puede marcar el trabajo ni escribir datos con un token caducado.
- La API no consulta el lease: solo espera el `NOTIFY` o su timeout.

**Limpieza**

- Los trabajos hechos se borran.
- Los fallidos se conservan mientras dure su «no reintentar antes de», para que la API no vuelva a encolar un trozo que acaba de fallar.

**Vigilancia**: el worker vigila la cola; la infraestructura vigila al worker (reinicio automático); la métrica de antigüedad del pendiente más viejo vigila que todo funcione.

## Gestión de fallos de AEMET

El worker clasifica cada fallo y lo trata según su tipo. Un fallo nunca sobrescribe datos buenos: si había datos, se conservan y la API los sirve marcados como antiguos.

| Tipo | Ejemplos | Qué hace el worker |
| --- | --- | --- |
| Pasajero | Timeout, error de conexión, 5xx | Vuelve a pendiente con backoff exponencial y jitter; suma un intento; tras N intentos, fallido |
| Rate limit | 429 | No cuenta como intento; pausa todo el worker según `Retry-After`, porque el límite es de la clave |
| Permanente de configuración | 401, 403 | No reintenta; para el worker y registra un error grave que requiere intervención |
| Permanente de petición | 400, estación o fecha inválidas | Fallido directamente: es un bug propio |
| Respuesta mal formada | JSON inválido, campos inesperados | Fallido, con un extracto de la respuesta en el log |
| No es fallo | «No hay datos para ese rango» | Se guarda el trozo vacío y el trabajo se da por hecho |

**Circuit breaker**: si fallan muchos trabajos seguidos, el worker deja de llamar a AEMET durante un tiempo. Los trabajos esperan en la cola. Después prueba con una sola llamada: si va bien, reanuda; si no, vuelve a esperar.

**Reglas comunes**

- Fallo parcial es fallo total: si el primer paso de AEMET funciona y el segundo falla, no se guarda nada.
- El worker hace `NOTIFY` también en los fallos, para que la API deje de esperar y sirva el dato antiguo, una respuesta parcial o un `503`.
- Un trozo fallido no bloquea la cola: la deduplicación solo afecta a los trabajos activos.

## Escalado y backpressure

AEMET es el recurso fijo: una clave con un rate limit que no escala. El diseño permite que todo lo demás crezca sin que crezcan las llamadas a AEMET.

| Componente | Cómo escala | Por qué |
| --- | --- | --- |
| API | Horizontal, N réplicas detrás de un balanceador | No guarda estado propio; la mayoría de peticiones solo leen la DB |
| Ingesta | Una sola instancia | Su ritmo lo marca AEMET, no la CPU; ser el único cliente de AEMET hace innecesario coordinar el rate limit |
| Postgres | Vertical; pool de conexiones (PgBouncer) y réplicas de lectura si hace falta | El volumen es pequeño; el primer límite con muchas réplicas son las conexiones |

**La carga de la ingesta depende de los datos, no del tráfico.** Gracias a la deduplicación, miles de peticiones sobre el día de hoy generan una descarga por estación en cada publicación de AEMET. El tamaño de la cola está acotado por el número de trozos caducados distintos, no por el número de peticiones.

**Backpressure.** El único caso que satura la ingesta son las descargas históricas grandes que nadie había pedido antes. Medidas, de fuera hacia dentro:

1. Máximo de trozos por petición; si se supera, `422`.
2. Prioridad: los trozos recientes pasan por delante de los históricos.
3. Cola con tamaño máximo: por encima del umbral, `503` con `Retry-After` estimado (pendientes ÷ ritmo de AEMET), con umbrales distintos por prioridad.
4. Límite de peticiones esperando por réplica (semáforo); el exceso recibe `503` al momento.
5. Timeouts acotados: si se agotan, se sirve lo que haya, marcado como antiguo o parcial.
6. Opcional: límite por cliente.

Para descargas realmente grandes, las alternativas son el patrón asíncrono (`202 Accepted` y consulta posterior) o un backfill lanzado a mano con baja prioridad.

**Estado compartido.** La frescura, el estado de publicación y la cola viven en Postgres, no en memoria, así que todas las réplicas ven lo mismo. Postgres es la pieza central y el único punto de fallo; su alta disponibilidad depende del servicio gestionado.

## Observabilidad

Dos métricas resumen la salud del sistema: el retraso de los datos por estación (ahora menos el último `fhora`), que dice si los traders tienen datos actuales, y la antigüedad del pendiente más viejo de la cola, que dice si la ingesta funciona.

**Logs estructurados (JSON)**

- Un `request_id` por petición, guardado también en la fila del trabajo, para enlazar los logs de la ingesta con la petición que los originó.
- Campos fijos: `station`, `chunk_day`, `job_id`, `attempt`.
- Eventos de la API: resumen de cada petición, rechazos por backpressure y timeouts.
- Eventos de la cola: encolado o deduplicado, reclamado, hecho, fallido y recuperado por lease caducado.
- Eventos de AEMET: cada llamada con código, latencia e intento; 429; cambios del circuit breaker; 401 como error grave.
- Eventos de datos: publicaciones detectadas, correcciones detectadas y escrituras rechazadas por el token.
- Nunca la clave de AEMET.

**Métricas (`/metrics`, Prometheus)**

| Ámbito | Métricas |
| --- | --- |
| Negocio | Retraso de los datos por estación |
| API | Peticiones por código y latencia; resultado de frescura por trozo; espera a la ingesta; timeouts y `503` |
| Cola | Pendientes por prioridad; en curso; fallidos; leases recuperados; antigüedad del pendiente más viejo |
| AEMET | Llamadas por código; latencia; 429; estado del circuit breaker |

**Health checks**

- `/health/live`: el proceso está vivo.
- `/health/ready`: la DB responde. No depende de AEMET: si dependiera, una caída de AEMET sacaría la API de servicio y dejaría de servir hasta los datos ya guardados.

**Alertas**: pendiente más viejo por encima de X minutos; retraso de los datos de más de 3 h; circuit breaker abierto más de N minutos; cualquier 401 de AEMET; tasa de trabajos fallidos por encima de un umbral.

**Trazas**: con OpenTelemetry, propagando el contexto en la fila del trabajo. Para la prueba basta el `request_id`.

## Estrategia de tests

La estrategia es una pirámide: muchos tests rápidos de funciones puras y pocos de extremo a extremo. El principio que lo hace posible: la hora actual siempre se pasa como parámetro, nunca se lee dentro del código, ni en Python ni con `now()` en SQL.

| Nivel | Qué cubre | Con qué |
| --- | --- | --- |
| Unitarios | Zonas horarias (offset, ambiguas, inexistentes); agregación con los ejemplos de DST del enunciado; media con nulos y cubo vacío; mapeo de campos; troceo; política de frescura; backoff; circuit breaker; estimación de `Retry-After` | Funciones puras; Hypothesis para propiedades de los cubos (cada medición en un solo cubo, sin huecos, días de 23, 24 o 25 h) |
| Cliente de AEMET | Flujo en dos pasos, codificación, «no hay datos», 429 con `Retry-After`, 5xx, timeout, JSON mal formado, 401, y su clasificación | HTTP simulado con `respx` y respuestas reales grabadas, sin la clave |
| Integración con Postgres | Deduplicación concurrente; reclamación atómica; lease caducado y poison job; token de lease; transacción ante fallos; upsert sin cambios; `NOTIFY` | Postgres real (testcontainers o docker-compose) |
| Extremo a extremo | Segunda petición igual → 0 llamadas a AEMET; 50 simultáneas → 1 llamada; AEMET caída → dato antiguo marcado o `503`; `422`; cola llena → `503` | API, worker y Postgres reales; AEMET simulada |
| Zona horaria del servidor | Toda la suite con `TZ` = UTC, Europe/Madrid y Asia/Tokyo | Matriz en la CI |

No se llama a la AEMET real en la CI, por inestable y por necesitar la clave; como mucho, un smoke test manual marcado aparte. Con poco tiempo, la prioridad son los tests de DST del enunciado, los de la cola contra Postgres y los de «N peticiones → 1 llamada a AEMET».

## Decisiones descartadas y mejoras futuras

| Opción | Decisión | Motivo |
| --- | --- | --- |
| SQLite | Descartada | Aguanta el volumen, pero es un archivo local: no admite varias réplicas ni un worker separado |
| Azure Service Bus como cola | Descartada por ahora | Deduplica por ventana de tiempo, no por trabajo activo: un trozo que vuelve a caducar dentro de la ventana se descartaría. Alternativa si el volumen crece o es el estándar de la empresa |
| Azure Storage Queues | Descartada | No deduplica |
| Llamada directa de la API a la ingesta (HTTP) | Descartada | Añade dependencia en ejecución y un salto de red; la encapsulación se consigue con el cliente de la ingesta |
| Scheduler de refresco preventivo | Descartado | El TTL ligado a la publicación esperada ya renueva a tiempo los datos recientes |
| Refresh-ahead al leer | Descartado | Con coalescing y publicación horaria, el beneficio es marginal |
| XFetch (caducidad probabilística) | Descartado | Útil con refrescos sin coordinación; aquí coordina la cola |
| Caché de respuestas agregadas (Redis) | Mejora futura | Solo si la agregación llega a costar CPU; obliga a invalidarla al recibir datos nuevos |
| Patrón asíncrono `202` y backfill | Mejora futura | Para descargas históricas muy grandes |
| Trazas con OpenTelemetry | Mejora futura | El `request_id` basta para la prueba |

**Pendiente de definir**: valores de timeout de la API, duración y renovación del lease, máximo de intentos, umbrales de backpressure y rango máximo por petición; seguridad (autenticación interna y Key Vault); despliegue (Container Apps, Postgres gestionado, migraciones); alta disponibilidad de Postgres; apagado ordenado; retención de datos; versionado de la API.
