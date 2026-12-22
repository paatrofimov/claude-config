---
name: bb-plugin-dev
description: "Разработка, установка и живая проверка плагина bb на Windows: где взять типы SDK, как посмотреть UI bb в браузере, чем опасна переустановка, ловушки SDK. Использовать вместе с bb-plugin-authoring, когда пишешь или ставишь плагин bb, проверяешь его UI или меняешь чужой плагин."
---

# Плагин bb на этой машине

Дополняет `bb-plugin-authoring`: там контракт SDK, здесь – что проверено на Windows и где теряется время.

## Типы SDK

- Сверять API по `.d.ts`, а не по справочникам скилла: `bundled-types/bb-plugin-sdk.d.ts` (бэкенд),
  `bb-plugin-sdk-app.d.ts` (фронтенд), `bb-plugin-sdk-testing.d.ts` (фейковый хост для тестов).
- В плагине, поставленном из git, `node_modules` без devDependencies – SDK там нет. Брать из `node_modules`
  заготовки `bb plugin new` или `npm pack @get-bb/plugin-sdk` в thread storage и распаковать `tar -xzf`.
- В `.d.ts` есть строка `export type { … }` на тысячи символов: в поиске исключать ее
  (`Where-Object { $_.Line -notmatch '^export type \{' }`), иначе она уходит в контекст целиком.

## Сборка и установка

- `bb plugin build` требует `bb.server` даже у плагина только с фронтендом: достаточно `server.ts`
  с пустой `export default async function plugin(_bb: BbPluginApi) {}`.
- `bb plugin install . --yes` – без `--yes` команда отказывается. Повторная установка того же пути обновляет плагин.
- Сменить источник (git → локальная папка форка) можно только через `bb plugin remove`, а он стирает настройки
  и хранилище плагина (например, историю его карточек в тредах). Перед remove – спросить пользователя.

## Живая проверка UI

- `bb browser-automation` на Windows не запускается (`DevBrowser has no runtime for win32-x64`).
  Работает claude-in-chrome: веб-версия bb по адресу `BB_SERVER_URL` из `bb --help` (обычно
  `http://127.0.0.1:38886`), DOM читать через `javascript_tool`.
- Язык UI в Chrome – язык браузера, а в приложении bb – язык Windows: строки, зависящие от
  `navigator.language`, в Chrome и в приложении разные.
- Строка треда в боковой панели: `[data-sidebar-thread-id]` – пустая ссылка поверх строки, а сама строка
  (`bb-sidebar-hover-actions-row`) – ее прабабушка, то есть элемент на два уровня выше: `:has(> * > [data-sidebar-thread-id])`.
- Слот `experimental_threadRowMetadata` виден только при `bb thread-list prefs set showRowMetadata true`.

## Ловушки SDK

- `bb.ui.requestInput`, вызванный внутри `execute` инструмента (даже без await), превращает ответ инструмента
  агенту в «жду пользователя». Форму для текущего вызова открывать из фонового цикла, запущенного при загрузке плагина.
- `PluginSidebarThread.latestAttentionAt` не меняется, когда тред начинает ждать ввода (`hasPendingInteraction`).
  Время начала ожидания SDK не отдает – его надо запоминать самому.
- Тред, ждущий формы плагина (`bb.ui.requestInput`), bb считает ждущим ввода: индикатор `waiting-for-input`
  и штатное уведомление push-notifications. Свой хук или скрипт уведомлений для этого не нужен.
