# Homework 006 — Observability VidHarbor и план Toxiproxy

Проверка выполнена 7 декабря 2026 года на локальном Compose-проекте `vidharbor-homework006`. Времена доказательств указаны в UTC. Московское время соответствует UTC+3.

## Рабочая копия

Ветка `feature/hw06-sec002-least-privilege`, HEAD `98c96166785294ce07da7232ede6b2be5d2f04a2` совпадает с локальной ссылкой `origin/feature/hw06-sec002-least-privilege`. До добавления этой заметки `git status --short --branch --untracked-files=all` показывал чистое рабочее дерево. Проверка использовала уже имеющиеся локальные ссылки Git.

Предыдущий коммит завершения проверки отката SEC-002, 132 отслеживаемых файла доказательств Homework 005, локальный launcher, FFmpeg override и снимок состава контейнеров сохранены. Существующий стенд проверен через браузер и Docker Desktop. Контейнеры, тома, секреты, настройки Grafana и исходные файлы стенда в рамках этой проверки не менялись.

## Последнее успешное видео

[Stories](http://127.0.0.1:8085/watch/f7746bf0-bf90-4c32-bd27-1a97dd1aeb4c) — единственное опубликованное видео, возвращённое [локальным каталогом](http://127.0.0.1:8085/api/catalog). Каталог сортируется по `ready_at DESC, id` и включает опубликованные поколения видео в состоянии `READY`. Код обработки сохраняет `Job.SUCCEEDED`, успешную попытку и публикацию в одной транзакции. Источники — [каталог](../../api/vidharbor/public_videos.py), [завершение попытки](../../api/vidharbor/job_attempts.py) и [публикация](../../api/vidharbor/publication.py).

| Идентификатор | Значение |
|---|---|
| `video_id` | `f7746bf0-bf90-4c32-bd27-1a97dd1aeb4c` |
| `job_id` | `09c6e163-573b-4cfb-b7e1-6c81492dd041` |
| `correlation_id` и `upload_id` | `1a888bdc-4a9a-4bc1-a7e2-35e3d760f9f4` |
| `trace_id` | `880ec3b0652841426739d926a983bc19` |
| `event_id` для `video.ready` | `078fd62a-8b04-4c56-943f-4d136a3ea5f1` |
| Поколение и попытка | Поколение 1, попытка 1 |

### Сопоставление по времени

| UTC 2026-12-07 | Событие в журнале Docker Desktop | Соответствующий span Tempo |
|---|---|---|
| 13:58:38.519 | Начало трассы HTTP PUT | `HTTP PUT /api/uploads/<uuid:upload_id>/content`, около 87 мс. Внутренний `upload.receive` около 18 мс |
| 13:58:39.091054 | `upload / job.created` | `job.create`, `663b3ec81070bcca` |
| 13:58:40.084431 | `relay / outbox.published` | `outbox.publish`, `7e20000b64b194b3`, около 58 мс |
| 13:58:40.314604 | `worker / worker.received` | `worker.process`, `04c1ea2e602cbd2f`, около 1,17 с |
| 13:58:41.444503 | `worker / processing.finished` | `ffmpeg.encode`, `6066909fa3d148fd`, около 1,06 с |
| 13:58:41.484159 | `worker / video.ready`, тот же `event_id`, что в Tempo | `video.publish`, `f89d2a3ae124f841` |
| 13:58:41.486896 | `worker / worker.delivery_released` | `worker.process`, `04c1ea2e602cbd2f` |

У всех шести записей журнала, найденных по `job_id`, совпадают `job_id`, `correlation_id`, `trace_id` и `video_id`. В Tempo по `span.vidharbor.video_id` найдена одна связанная трасса с восемью span в `upload`, `relay` и `worker`. Поиск Tempo вернул длительность цепочки около 2,97 с. HTTP PUT и POST complete вернули 200. Момент `video.ready` по московскому времени — 16:58:41.

В Prometheus был выполнен диапазонный запрос `vidharbor_processing_jobs{state="ready"} or vidharbor_attempt_duration_seconds_count` за 13:58:20–13:59:00 UTC с шагом 5 с. На точке вычисления 13:58:40 обе серии были 0. На 13:58:45 обе стали 1. В коде экспортёра метка `ready` этой метрики соответствует `Job.SUCCEEDED` текущего поколения. В 14:57:39.073 UTC `ready=1`, `queued=0`, `processing=0`, `failed=0`, `retry_wait=0`, `cancelled=0`, счётчик завершённых попыток равен 1. Это временная корреляция агрегатов. В этих сериях нет меток `job_id` или `trace_id`, а времена range query соответствуют шагам вычисления.

Источники runtime — [Tempo trace API](http://127.0.0.1:13207/api/traces/880ec3b0652841426739d926a983bc19), [исторический запрос Prometheus](http://127.0.0.1:13907/api/v1/query_range?query=vidharbor_processing_jobs%7Bstate%3D%22ready%22%7D%20or%20vidharbor_attempt_duration_seconds_count&start=1796651900&end=1796651940&step=5s) и экран **Docker Desktop → Logs** с фильтром по `job_id`.

### Состояние и ограничения проверки

- [Grafana](http://127.0.0.1:13007/d/vidharbor-overview/vidharbor-observability) показала дашборд. [Tempo readiness](http://127.0.0.1:13207/ready) вернул `ready`. На [Prometheus Targets](http://127.0.0.1:13907/targets) было 7 из 7 целей UP, включая `metrics:9100` и Tempo. `vidharbor_metrics_collection_up=1` подтверждает свежий снимок collector.
- Доступ к Docker CLI из песочницы ограничен. Журналы прочитаны в Docker Desktop. Прямую строку `Job` в PostgreSQL не запрашивали. `SUCCEEDED` подтверждается согласованными признаками публикации, журналом и метрикой, а закрытый API автора потребовал входа. HLS-плейлист указан в каталоге, фактическое воспроизведение здесь не проверялось.
- Тестовый MP4 из предыдущего этапа сохранился в `outputs`. По каталогу, логам и трассе нельзя подтвердить, что под заголовком «Stories» загружен именно этот файл.
- Tempo настроен на хранение блоков 1 ч, Prometheus — на 6 ч и 128 МБ, Docker — на ротацию логов 1 МБ × 3 на контейнер. Исторические ссылки зависят от retention. Время исчезновения блоков Tempo зависит от compaction. Снимок значений и выбранные события зафиксированы выше.

## Три панели Grafana

Источник всех трёх панелей — **VidHarbor Prometheus**, UID `vidharbor-prometheus`, внутренний URL `http://prometheus:9090`. Prometheus опрашивает Metrics Collector по `metrics:9100/metrics`, job `vidharbor-durable`, каждые **5 с** с тайм-аутом запроса **2 с**. Grafana обновляется каждые **5 с**. Collector запускает отдельный сбор и ждёт **5 с после завершения** до следующего, с бюджетом **5 с** на выполнение и максимальным возрастом снимка **15 с**. Соседние точки Prometheus могут содержать один снимок. Если снимок просрочен или последняя попытка сбора неудачна, exporter отдаёт `vidharbor_metrics_collection_up=0` без панельных рядов.

| Панель | Точный PromQL | Источник и единица | Назначение и действия при отклонениях |
|---|---|---|---|
| **Dependency health** | `vidharbor_backend_up` | Metrics Collector, `backend=postgres` по чтению PostgreSQL и `backend=rabbitmq` по пассивным AMQP-запросам. Безразмерный gauge, 1 — чтение успешно, 0 — проверка не прошла. В 14:57:39 UTC обе серии равны 1. | При 0 проверить, какой backend указан, и сопоставить с `/health/ready`, логами и состоянием зависимости. При пропаже серии сначала проверить `up{job="vidharbor-durable"}`, `vidharbor_metrics_collection_up` и журнал `metrics.collection_failed`. Ошибка ещё при открытии SQL-соединения может сорвать весь сбор. Алерт `VidHarborDependencyUnavailable` требует 0 в течение 15 с. |
| **Ready queue and DLQ depth** | `vidharbor_queue_ready_messages` | RabbitMQ, пассивный `queue_declare` для `video.jobs` и `video.dlq`. Gauge в сообщениях, готовых к выдаче. Уже выданные и неподтверждённые сообщения в число не входят. Обе очереди показали 0. | Рост `video.jobs` сверить с `vidharbor_queue_consumers`, долгими попытками, логами worker и Outbox. Рост `video.dlq` расследовать по связанным job/attempt и причине терминального сбоя. При исчезновении рядов проверить сборщик и доступность RabbitMQ. |
| **Webhook states** | `vidharbor_webhook_deliveries` | PostgreSQL, количество записей `Delivery` по `state`. Gauge в доставках, `pending`, `sending`, `written`, `failed`, `blocked`, `cancelled`. Все шесть серий равны 0. | При длительном `pending` проверить `due_at`, наличие штатного или тестового notifier в нужном проекте и доступность receiver. При длительном `sending` проверить lease и журнал sender. `failed` требует проверки исчерпания повторов, `blocked` — ответа получателя или конфликта записи. Сверять квитанцию по тому же `event_id`. Алерт `VidHarborWebhookNeedsReview` срабатывает при положительном числе `failed\|blocked` в течение 30 с. |

Штатный профиль `notifications` не включён в launcher проекта. Нули в Webhook states означают отсутствие записей `Delivery` в этом снимке. Наличие `video.ready` подтверждает публикацию видео. Для доказательства отправки нужна отдельная запись доставки и квитанция получателя.

Исходники — [дашборд](../../config/observability/dashboards/vidharbor.json), [источники Grafana](../../config/observability/grafana-provisioning/datasources/vidharbor.yaml), [Prometheus](../../config/observability/prometheus.yml), [exporter](../../api/vidharbor/metrics.py), [sampler](../../api/vidharbor/metrics_sampler.py) и [алерты](../../config/observability/alerts.yml).

## План внедрения Toxiproxy

Только проектирование. Toxiproxy и тестовый receiver не добавлены, ни один сбой не запускался. Для будущих экспериментов использовать текущие Compose-файлы и профиль `observability` как основу отдельного проекта `vidharbor-homework006-chaos`. Выделить новые тома PostgreSQL, RabbitMQ, медиа и телеметрии, отдельную БД, учебные секреты и свободные loopback-порты. Это позволит повторить эксперименты и сохранить «Stories» и телеметрию основного стенда.

### Предлагаемые изменения в конфигурации

1. Добавить локальный `compose.chaos.yaml` и профиль `chaos`. На реализации закрепить версию и digest официального образа `ghcr.io/shopify/toxiproxy`. Хранить описание включённых прокси без toxics в отдельном JSON и загружать его при старте. Зафиксировать `--context desktop-linux`, имя проекта и явный список Compose-файлов. Профиль управляет запуском сервисов, а overrides существующих сервисов применяются при подключении самого файла. Launcher должен проверять оба условия.
2. Подключить Toxiproxy только к внутренней сети `chaos_backend` с `internal: true`. Подключить туда зависимости и нужных клиентов. Сервисы с браузерными портами и телеметрией могут также оставаться в обычной сети нового проекта. Admin API привязать к loopback внутри namespace Toxiproxy, управление выполнять из этого контейнера. Порты прокси, receiver и admin API на хосте не публиковать.
3. В текущих [настройках Django](../../api/vidharbor/settings.py) адрес PostgreSQL фиксирован как `db:5432`, а AMQP использует `rabbitmq:5672`. Прокси слушают те же порты, поэтому достаточно менять имена хостов в примонтированном только для этого проекта модуле `DJANGO_SETTINGS_MODULE`. Выбрать клиентов и маршрут через параметры локального override. В первую очередь это `api`, `upload`, `relay`, `worker` и `metrics`. Роутинг `cleanup` расширять только при проверке его поведения. Контейнерные проверки здоровья самих БД и брокера, bootstrap SEC-002, `migrate` и `db-policy` оставлять на прямых соединениях. Прямые проверки служат контролем во время сбоя.
4. Для Webhook добавить отдельные `notifier-chaos` и `test-receiver` с `network_mode: service:toxiproxy`. Общий loopback позволит использовать уже существующий флаг `--allow-test-loopback` вместе с `--allow-host 127.0.0.1`. Штатный `notifications` оставить выключенным. Receiver на `127.0.0.1:18081` принимает только тестовый протокол, проверяет подпись и возвращает точный ACK для неизменного `event_id`. Можно переиспользовать [test_receiver.py](../../api/vidharbor/test_receiver.py) с wrapper и отдельной ролью для его `ReceiverRow` в новой тестовой БД. У `vh_notifier` прав на эту таблицу нет. Существующие роли sender и production-валидация адресов сохраняются.

Справка — [Toxiproxy, маршруты и HTTP API](https://github.com/Shopify/toxiproxy#usage), [сети Compose](https://docs.docker.com/reference/compose-file/networks/) и [network_mode](https://docs.docker.com/reference/compose-file/services/#network_mode).

### Эксперименты и критерии восстановления

Параметры ниже предложены для будущих локальных прогонов. Интервалы измерять по UTC, проверять по одному сценарию и маркировать отдельным свежим тестовым видео.

| Сценарий | Маршрут и воздействие | Что проверять и как восстановить |
|---|---|---|
| **Задержка PostgreSQL** | Клиенты → `toxiproxy:5432` → `db:5432`. `latency` на `downstream`, 3 000 мс, `jitter=0`. PostgreSQL продолжает работать. | Снять HTTP latency, `/health/ready`, логи SQL/worker и состояние collector. Задержка затрагивает и handshake, поэтому при текущем `connect_timeout=2` возможен отказ подключения, а при превышении бюджета sampler — пропажа рядов. Это фиксировать отдельно от latency установленного соединения. Для чистого измерения ответа можно использовать предварительно открытое тестовое соединение. Восстановление — снять toxic, дождаться новых соединений, свежих метрик и успешного запроса. Проверить, что задание дошло до терминального состояния и публикация не продублировалась. |
| **Периодические обрывы RabbitMQ** | `relay`, `worker` и наблюдаемые клиенты → `toxiproxy:5672` → `rabbitmq:5672`. `reset_peer` с `timeout=0` и полной интенсивностью на коротких повторяемых окнах. Например, 5 с воздействия, затем до 30 с на восстановление связи, три цикла при успешном восстановлении между ними. | Проверять ошибки publisher/consumer, reconnect, `vidharbor_command_outbox_pending`, возраст Outbox, число consumers, `video.jobs` и `video.dlq`. Повторная выдача сообщения возможна при обрыве до подтверждения. Проверить единственное опубликованное поколение и отсутствие дублей READY. Восстановление — снять toxic, дождаться возвращения consumers и опустошения очереди и Outbox до исходных значений. |
| **Нет ACK от тестового Webhook receiver** | `notifier-chaos` → `http://127.0.0.1:18080/video-ready` → Toxiproxy → `127.0.0.1:18081`. `timeout` с `timeout=0` на `downstream` пропускает запрос и отбрасывает байты ответа. Для сценария именно молчания удерживать сокет открытым в тестовом wrapper дольше 5 с после записи, иначе EOF со стороны receiver может привести к раннему обрыву. Запустить одну отправку `--once` для подготовленного события. | Сверить, что receiver принял подписанный запрос, а sender получил `transport_error` и вернул Delivery в `PENDING` с новым `due_at`. Замерить, прошёл ли клиент через штатный HTTP timeout 5 с. Если receiver успел зафиксировать запись, повтор должен вернуть ACK для того же `event_id` без второй записи. Снять toxic, дождаться `due_at`, повторить отправку и проверить `WRITTEN`. Первая повторная попытка планируется примерно через 60 с от начала доставки. При исчерпании лимита сначала восстановить receiver и только затем повторить обработку существующего события в тестовом проекте. |

Перед каждым сценарием сверить Compose project и маршруты по разрешённой конфигурации, удостовериться, что прокси включены и без toxics, а доступ к БД и RabbitMQ напрямую и через нужный прокси работает. Нужны исходные `/health/ready`, UP всех целей Prometheus, свежий collector, состояние consumers, глубина очередей, счётчики Outbox и одна успешная пробная обработка с полным набором идентификаторов. Для Webhook отдельно подтвердить локальный ACK на базовом тестовом событии и использование только loopback-получателя. Секреты и тела запросов в доказательства не включать.

Поведение при закрытии сокета получателем подтверждено по [реализации timeout в Toxiproxy](https://github.com/Shopify/toxiproxy/blob/main/toxics/timeout.go).

Аварийный выход — удаление toxics выбранного прокси или `POST /reset` исключительно на admin API проекта chaos. Во всех сценариях после восстановления дождаться устойчивых результатов хотя бы на трёх последовательных опросах, повторить прямую и проксированную проверку, проверить целостность задания, попытки и видео. Для выхода из тестовой маршрутизации вернуть прямые адреса и пересоздать только затронутые клиенты проекта chaos, сохранив тома. Зафиксировать время внесения и снятия воздействия. Интервалы, версия образа, ACL receiver, сетевые изоляции и критерии в таблице требуют проверки на этапе реализации.
