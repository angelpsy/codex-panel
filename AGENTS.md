# Архитектура Codex Panel

Целевая архитектура — гексагональный модульный монолит. Эти требования описывают направление развития и применяются к новым изменениям независимо от текущего расположения старого кода.

## Границы и зависимости

- Домен содержит правила запросов, группировки, ручного режима, отмены и паузы. Он работает с данными и не импортирует HTTP, файловую систему, SQL, subprocess, Hammerspoon или конкретные адаптеры.
- Прикладные сценарии вызывают выходные порты. Контракты портов принадлежат приложению. HTTP, CLI и фоновые обработчики вызывают одинаковые сценарии через входные интерфейсы.
- Адаптеры реализуют хранение, конфигурацию, наблюдение Codex, доставку сообщений и управление Desktop. SQL, UI-подписи, протокол Hammerspoon и разбор вывода CLI принадлежат адаптерам.
- Сборка зависимостей выполняется на внешней границе приложения. Запрещены скрытый импорт сервера из ядра, поиск адаптеров через глобальный реестр и динамические импорты для передачи контекста.
- Порты выражают операции приложения и их гарантии. Не передавайте в ядро пути, SQL, HTTP-ответы или произвольный объект со всеми функциями сервера. Не создавайте абстракции без текущего потребителя.
- Клиент разделяет представление, состояние/команды и сетевой транспорт. Сетевые ошибки не изменяют DOM. Подключение таймеров и обработчиков должно иметь симметричное отключение.

## Владение подсистемами

- Execution владеет запросами, очередью и группами, ручным режимом, паузой, отменой и сверкой. Chats владеет закреплениями, выбором и представлением чатов. Actions владеет каталогом и снимком действия. Access владеет приглашениями и сессиями доступа.
- Межмодульные вызовы используют публичные интерфейсы владельца. Не импортируйте внутренние сценарии соседнего модуля, не читайте его файлы/таблицы и не передавайте весь объект собранного приложения. Неизменяемые значения на границе допустимы; общий изменяемый контекст — нет.
- Runtime получает готовые сценарии, исполнителей и ресурсы. Он не выбирает backend, не собирает сервисы доступа/отмены и не строит пользовательские проекции. Bootstrap не является зависимостью runtime, домена, сценариев или адаптеров.
- Совместимые внешние точки запуска могут делегировать в bootstrap. Внутренний код не должен пользоваться такими входами как способом получить зависимости.
- Код backend размещается в `backend/src/panel`. Прикладные модули находятся в `panel/modules`, сетевые входы в `panel/adapters/inbound`, инфраструктура в `panel/adapters/outbound`. Клиент находится в `frontend`. Размещение данных и выбор ресурсов задаются настройками запуска.
- Контракт клиента генерируется из схемы HTTP. Прикладной код клиента получает причины ошибок gateway. HTTP-коды и маршруты принадлежат сетевому адаптеру.
- При добавлении прикладного файла укажите владельца и публичность в проверках границ. Проверки должны обнаруживать запрещённые импорты, циклы и обход через динамические импорты. Текущая карта реализации — [границы модулей](docs/module-boundaries.md); физическое расположение файлов может меняться без изменения этих правил.

## Гарантии поведения

- UUID запроса обеспечивает идемпотентный приём. Снимок промпта и конфигурации фиксируется при приёме.
- После начала доставки неопределённый результат требует сверки. Автоматическая повторная отправка такого запроса запрещена.
- Записывайте доказательства начала доставки до внешнего вызова. Сохраняйте совместимость с ранее созданными журналами.
- На чат работает один координатор. UI Desktop является общим ресурсом. Ожидание ответа агента освобождает UI для других операций.
- Намерение Stop сохраняет паузу до внешнего нажатия. Отмена и восстановление не должны автоматически возобновлять намеренно остановленную очередь.
- Базы Codex доступны только для чтения. Отсутствующие базы не создаются автоматически.
- Сохраняйте приоритет подтверждённого ручного режима и порядок групп запросов.
- Области блокировок, атомарность записи и неопределённые исходы входят в контракт порта. Миграция хранилища должна сохранять эти гарантии.
- Диагностика читает состояние и выдаёт идентификаторы, фазы и ревизии. Промпты, ключи, коды сопряжения и значения cookie в диагностический вывод не включаются.

## Проверки и изменения

После каждого этапа архитектурной миграции запускайте автоматические Python, JavaScript и Lua-проверки. Проверяйте границы зависимостей и контракты портов, особенно повтор команды, частичный сбой, отмену, восстановление и конкуренцию. Живые тесты Desktop отделены от автоматических проверок с заглушками.

Обновляйте архитектурные инструкции при изменении целевых правил. Описание временного состояния реализации, прогресса и результатов тестов храните в обычной документации.

## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

When the user types `/graphify`, use the installed graphify skill or instructions before doing anything else.

Rules:
- When graphify-out/graph.json exists, use the graph before your first grep, search or source-file read for a codebase question, and put this rule in every subagent prompt that explores code. For a precise structural lookup, run a terse `file:line` command — `graphify def NAME`, `graphify callers NAME` / `graphify callees NAME` (add `--depth 3` for callers of callers), `graphify chain FROM TO`, `graphify importers FILE`, `graphify tests NAME`, or `graphify outline FILE`; `callers` already cross-checks with rg, so do not grep again to confirm. Use `graphify query "<question>"` for a broad question about how a feature spans files. Read raw files only for the lines these commands point to. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. When the answer is under a Markdown heading, `graphify section "<heading>"` prints that section's text, so the .md need not be opened. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- Dirty graphify-out/ files are expected after hooks or incremental updates; dirty graph files are not a reason to skip graphify. Only skip graphify if the task is about stale or incorrect graph output, or the user explicitly says not to use it.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).
- A committed graphify-out/graph.json is rewritten whole on every build, so a large diff to it in a pull request is expected. Do not flag it as churn or suggest skipping the graph rebuild or its hooks.
