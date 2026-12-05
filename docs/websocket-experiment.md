# Проверка CODEX_APP_SERVER_WS_URL — завершена

4 декабря 2026 года, CLI `0.173.0-alpha.4.1`.

**Результат:** Desktop и внешний клиент подключились к одному серверу; отправка, выбор модели и восстановление через API работают. Требование сохранения встроенных инструментов Desktop не выполнено. Экспериментальный режим отменён, обычный Desktop восстановлен.

| Проверка | Результат |
| --- | --- |
| Общий сервер Desktop и внешнего клиента | Подтверждён: текущий чат появился в loaded/list daemon; отдельного stdio-сервера Desktop не было |
| Внешняя отправка в тестовый чат | Ответ `PANEL_WS_OVERRIDE_OK`, ход completed |
| Модель действия | `gpt-6.2-sol`, effort `low`, подтверждены уведомлением settings |
| Восстановление без нового сообщения | `thread/settings/update` вернул `gpt-6.2-astra`, effort `medium`, исходный collaborationMode |
| Следующий ход без override | Ответ `PANEL_WS_RESTORED_OK`; Astra/medium подтверждены состоянием сервера |
| Встроенные инструменты Desktop в WebSocket-режиме | Не сохранены: runtime удалил namespace mcp__codex_app, discovery не нашёл его инструментов |
| Откат | Обычный Desktop снова предоставляет read_thread; оба ответа прочитаны этим инструментом |

Это подтверждение работоспособности внутреннего экспериментального маршрута, а не публичного поддерживаемого контракта. Все встроенные инструменты по отдельности не тестировались: потеря целого namespace управления Desktop уже нарушает обязательное условие. Сетевой TCP-порт не открывался.

## Журнал эксперимента


User authorized testing Desktop and panel on the same server, command delivery and model restore, preserving Desktop tools.

Start: 4 December 2026. Desktop PID before restart 8736; daemon PID 8192, standard Unix socket.

Transport under test: `CODEX_APP_SERVER_WS_URL=ws+unix://localhost${HOME}/.codex/app-server-control/app-server-control.sock:/rpc`. Installed WebSocket library supports ws+unix, so no TCP listener or proxy is needed. Built-in route sees localhost and does not select a SOCKS proxy.

Helper `scripts/experiment-desktop-websocket.py` restarts Desktop and automatically restores normal launch after five minutes unless `docs/websocket-experiment.confirmed` exists. Do not create confirmation until built-in Desktop tools have actually succeeded. Log: `docs/websocket-experiment.log`.

After restart: check `probe-app-server.py` loaded threads; verify a built-in Desktop tool via actual call. If available, mark confirmation and continue the test. Otherwise allow/perform rollback and record tool failure. Test chat: `e3e18448-3cb9-524b-a4d9-76ee58835acd`. Main chat: `02f5f75a-167b-51ec-8db8-e374106e644a`.

Then read settings, require idle test chat, send external command with model override gpt-6.2-sol/low, wait completion, restore original settings using thread/settings/update, and verify following turn. Preserve collaborationMode and do not alter permissions. Commands must remain harmless marker responses. Built-in read_thread must confirm same results in Desktop.

## Observed results before rollback

- Desktop PID 17129 connected via ws+unix to daemon PID 8192. No separate Desktop stdio server was present. External `thread/loaded/list` contained the main chat `02f5f75a-167b-51ec-8db8-e374106e644a`.
- The `mcp__codex_app` namespace was explicitly removed by runtime after restart; tool discovery returned no `mcp__codex_app__*`. Shell tools remained available. Thus Desktop tools preservation failed; no confirmation file was created.
- External client resumed the idle disposable test chat and read original settings: gpt-6.2-astra / medium.
- External `turn/start` with gpt-6.2-sol / low completed turn `a974ea1e-bb19-5042-9f56-9064fd1a8497`. Settings notification confirmed Sol/low.
- `thread/settings/update` restored model, effort and original collaborationMode without creating a new turn.
- A subsequent `turn/start` without model overrides completed turn `43ce3c3c-3ad9-51ce-9ece-d269b6a800a3`. Settings notification and a subsequent resume response confirmed Astra/medium.
- Test client unsubscribed from the test thread. Desktop-side read_thread could not be called because that namespace was absent. Response text must still be checked after rollback; completion and model state were confirmed by RPC.

Outcome: transport and model APIs work, but this launch configuration fails the explicit requirement to preserve Desktop tools. Returning to normal Desktop. The experimental daemon will be stopped to release its loaded chats before normal Desktop resumes them. This is not a production-ready launch configuration.


## Завершение отката

Журнал `websocket-rollback.log` подтвердил остановку daemon и запуск обычного Desktop. Команда `codex app-server daemon stop` сначала запросила завершение, а через 60 секунд зафиксировала `shutdown_forced`. Попытка отдельного API-прерывания текущего хода не является доказательством мягкого завершения; фактический результат берём из журнала CLI.

После возврата namespace `mcp__codex_app` выполнен реальный `read_thread`: оба тестовых хода имеют completed и ожидаемые тексты ответа. Тестовый чат остался на Astra/medium по последней проверке общего сервера. Общий daemon остановлен. Файл подтверждения WebSocket-режима не создавался.

Для дальнейшей интеграции потребуется способ передать общий сервер в штатный жизненный цикл Desktop вместе с его встроенными инструментами. Простое переключение транспорта env-флагом это требование не выполняет. Рабочий ограниченный вариант для панели остаётся `codex queue` с текущей моделью чата.
