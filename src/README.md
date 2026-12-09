# Точки запуска Codex Panel

Этот каталог содержит совместимые точки запуска. Основной Python-пакет находится в [backend/src/panel](../backend/src/panel), клиент — в [frontend](../frontend).

- `server.py` запускает HTTP-сервис и встроенный runtime на SQLite.
- `pairing.py` выдаёт одноразовый код.
- `cancellation.py` сохраняет команду `--guard`, которую вызывает Hammerspoon.

`mise run start`, `mise run dev` и `mise run pair` используют прежние пути. Для установленного Python-пакета корень проекта можно указать через `PANEL_PROJECT_ROOT`. При запуске из checkout путь определяется по маркерам проекта, независимо от рабочего каталога.

`npm --prefix frontend run build` собирает готовые статические модули в `frontend/dist`. По умолчанию сервер отдаёт ES-модули из `frontend/src`. Чтобы раздавать результат сборки, задайте `PANEL_ASSET_DIR` абсолютным путём к `frontend/dist`.

Локальные данные находятся в `.local`. Путь к SQLite панели выбирается в `.local/panel-storage`. Старые журналы JSON доступны для чтения и импорта. Панель открывает базы Codex только для чтения.

[Границы модулей](../docs/module-boundaries.md) · [Запуск и проверки](../docs/web-panel.md)
