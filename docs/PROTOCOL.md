# Протокол Durak LAN

Документ описывает проводной формат сообщений, UDP-обнаружение и поведение
сторон. Реализация: [`durak_lan/network/protocol.py`](../durak_lan/network/protocol.py),
[`discovery.py`](../durak_lan/network/discovery.py),
[`server.py`](../durak_lan/network/server.py),
[`client.py`](../durak_lan/network/client.py). Схемы соответствуют версии
протокола `PROTOCOL_VERSION = 1` и приложению `1.0.0`.

## 1. Транспорт и кадрирование

- TCP-порт стола по умолчанию — `54322`. Если он занят, сервер последовательно
  пробует следующие восемь портов (`54323`…`54330`). Фактический порт
  возвращается в `lobby_state` и анонсе.
- Поток TCP разбит на кадры: **один JSON-объект в UTF-8, завершённый `\n`**
  (`0x0A`). Внутри JSON допускается `\r\n`, но сервер отправляет только `\n`.
- Один кадр — не более **64 КБ (65 536 байт)**, включая перевод строки.
  Превышение, невалидный UTF-8, не-JSON, не-объект или отсутствие непустого
  строкового `type` — ошибка `ProtocolError`; соединение закрывается.
- Сервер и клиент буферизуют частично полученные кадры (`MessageReader`).
  После ошибки буфер очищается.
- Поля, не перечисленные в схеме, следует игнорировать (прямая
  совместимость); отсутствие обязательных полей — ошибка.

Пример кадра в потоке (переводы строк показаны явно):

```text
{"type":"join","name":"Аня","version":"1.0.0","protocol":1}\n
{"type":"joined","player_id":"9f3a1c2b","name":"Аня","version":"1.0.0"}\n
```

## 2. UDP-обнаружение

Хозяин стола каждые **2,5 секунды** отправляет на широковещательный адрес
`255.255.255.255` (UDP-порт **54321**) один JSON-объект без завершающего
перевода строки (он допустим при разборе):

```json
{
  "type": "durak_announce",
  "name": "Стол «Пятница»",
  "tcp_port": 54322,
  "version": "1.0.0",
  "players": 2,
  "max_players": 6,
  "rules": {
    "transfer_enabled": true,
    "max_throw_in_first_bout": 5,
    "max_throw_in_later_bouts": 6,
    "trump_swap_enabled": true,
    "deck_size": 36
  }
}
```

Обязательные поля: `type`, `name`, `tcp_port`, `version`, `players`.
`max_players` и `rules` — необязательные дополнения; клиент показывает правила,
если они есть. IP-адрес хоста берётся из адреса отправителя UDP-датаграммы.

| Поле | Тип | Смысл |
| --- | --- | --- |
| `type` | строка | всегда `"durak_announce"` |
| `name` | строка, 1–64 символа | название стола |
| `tcp_port` | целое 1…65535 | TCP-порт для подключения |
| `version` | строка | версия приложения хоста |
| `players` | целое ≥ 0 | игроков за столом сейчас (включая хозяина) |
| `max_players` | целое 2…6 | вместимость стола |
| `rules` | объект `RuleVariant` | текущие правила стола |

Клиент (`DiscoveryListener`) слушает UDP-порт, хранит записи по ключу
`(ip, tcp_port)` и считает запись устаревшей, если анонса не было более
**8 секунд**. Некорректные датаграммы игнорируются. Широковещание может
блокироваться firewall или гостевым Wi-Fi; ручное подключение по IP работает
независимо от него.

## 3. Сообщения клиента серверу

Все сообщения — JSON-объекты с полем `type`.

| `type` | Поля | Когда допустимо |
| --- | --- | --- |
| `join` | `name: str`, `version: str`, `protocol: int` | первое сообщение соединения |
| `ready` | `ready: bool` | лобби; только гость |
| `set_rules` | `rules: RuleVariant` | лобби; только хозяин |
| `start_game` | — | лобби; только хозяин; все гости готовы, игроков ≥ 2 |
| `action` | `action: Action` | фаза `playing`; только участник партии в свой ход |
| `chat` | `text: str` | после входа, в любой фазе; текст 1…300 символов после очистки |
| `back_to_lobby` | — | фаза `finished`; только хозяин |
| `leave` | — | после входа; сервер закрывает соединение |
| `ping` | `t: любое JSON-значение` | в любой момент; ответ — `pong` |

До `join` разрешены только `join` и `ping`; остальные сообщения получают
`error` с кодом `not_joined` и `fatal: true`.

### `join`

```json
{"type":"join","name":"Аня","version":"1.0.0","protocol":1}
```

- Имя очищается: удаляются управляющие и запрещённые символы, пробелы
  схлопываются, длина — до 20 символов. Пустое имя становится `"Игрок"`.
- Одинаковые имена получают суффиксы `" (2)"`, `" (3)"` и т. д.
- Если `protocol` присутствует и не равен `1`, сервер отвечает
  `error {code: "version_mismatch", fatal: true}` и закрывает соединение.

### `action`

```json
{"type":"action","action":{"type":"defend","card":"KD","target":"QD"}}
```

Поле `action` — объект действия:

| `type` действия | Поля | Смысл |
| --- | --- | --- |
| `attack` | `card` | первая атака (на пустом столе) или подкидывание |
| `defend` | `card`, необязательный `target` | побить атаку `target` картой `card`; без `target` движок выбирает первую подходящую непобитую атаку слева направо |
| `transfer` | `card` | перевести все атаки на следующего игрока картой того же достоинства |
| `take` | — | забрать все карты со стола |
| `pass` | — | больше не подкидывать в этом окне подкидывания |
| `swap_trump` | — | обменять младший козырь на нижнюю карту колоды до первой атаки |

`card` и `target` — строковые коды карт. Сервер проверяет действие через
`Game.apply`; при отказе приходит `error` с кодом `illegal_action` и русским
пояснением, состояние партии не меняется.

### `chat`

```json
{"type":"chat","text":"Хорошая партия!"}
```

Сервер удаляет управляющие символы, заменяет переводы строк пробелами,
схлопывает пробелы и обрезает текст до 300 символов. Пустой текст после
очистки даёт `error {code: "empty_chat"}`. Rate-limit отсутствует.

## 4. Сообщения сервера клиенту

| `type` | Поля | Назначение |
| --- | --- | --- |
| `joined` | `player_id`, `name`, `version` | ответ на успешный `join` |
| `lobby_state` | `you`, `players`, `rules`, `host_id`, `room_name`, `phase`, `can_start`, `min_players`, `max_players`, `your_ready` | состояние комнаты; рассылается каждому с его `you`/`your_ready` |
| `start_game` | `your_id`, `hand`, `players`, `rules` | начало партии; `hand` — только рука получателя |
| `game_state` | `state` | персональное состояние партии `Game.view(player_id)` |
| `game_over` | `result` | итог партии или признак прерванной партии |
| `chat` | `from`, `name`, `text`, `system`, `timestamp` | сообщение чата или системное уведомление |
| `error` | `code`, `message`, `fatal` | ошибка запроса; при `fatal: true` соединение закрывается после отправки |
| `player_left` | `player_id`, `name` | игрок покинул стол (в фазе `finished` или в лобби) |
| `room_closed` | `reason`, `message` | стол закрыт хозяином/сервером |
| `pong` | `t` | эхо `ping` |

### `joined`

```json
{"type":"joined","player_id":"9f3a1c2b","name":"Аня","version":"1.0.0"}
```

`player_id` — случайный идентификатор из 8 hex-символов. Он используется в
полях `you`, `from`, `attacker`, `defender` и т. д. Сразу после `joined`
сервер отправляет `lobby_state`.

### `lobby_state`

```json
{
  "type": "lobby_state",
  "you": "9f3a1c2b",
  "players": [
    {"id": "host-a1b2", "name": "Иван", "seat": 0, "ready": true, "is_host": true, "connected": true},
    {"id": "9f3a1c2b", "name": "Аня", "seat": 1, "ready": true, "is_host": false, "connected": true}
  ],
  "rules": {
    "transfer_enabled": true,
    "max_throw_in_first_bout": 5,
    "max_throw_in_later_bouts": 6,
    "trump_swap_enabled": false,
    "deck_size": 36
  },
  "host_id": "host-a1b2",
  "room_name": "Стол Ивана",
  "phase": "lobby",
  "can_start": true,
  "min_players": 2,
  "max_players": 6,
  "your_ready": true
}
```

- `players` идут в порядке рассадки: хозяин первым, остальные — в порядке
  входа. Поле `seat` совпадает с индексом в списке.
- `can_start` истинно, когда в лобби не меньше двух игроков и все гости
  готовы; хозяин считается готовым всегда.
- `phase` в `lobby_state` — `"lobby"` (в том числе после `back_to_lobby`).
- При подключении/отключении гостя обновлённый `lobby_state` получают все
  участники; у каждого свой `you` и `your_ready`.

### `start_game`

```json
{
  "type": "start_game",
  "your_id": "9f3a1c2b",
  "hand": ["8S", "9S", "10S", "KD", "6H", "KH"],
  "players": [
    {"id": "host-a1b2", "name": "Иван", "seat": 0},
    {"id": "9f3a1c2b", "name": "Аня", "seat": 1}
  ],
  "rules": {"transfer_enabled": true, "max_throw_in_first_bout": 5,
            "max_throw_in_later_bouts": 6, "trump_swap_enabled": false, "deck_size": 36}
}
```

В `hand` — только карты получателя (6 карт на старте). Сразу после
`start_game` каждому участнику приходит первый `game_state`.

### `game_state`

Поле `state` — словарь `Game.view(player_id)`:

| Ключ | Тип | Описание |
| --- | --- | --- |
| `you` | строка | идентификатор получателя |
| `seq` | целое | номер состояния; увеличивается на 1 с каждым успешным действием |
| `rules` | объект | `RuleVariant` на момент партии |
| `players` | список | `{id, name, seat, cards, finished, is_attacker, is_defender, is_thrower, is_you}`; `cards` — количество карт, сами карты не раскрываются |
| `phase` | строка | `"attack"`, `"defense"` или `"finished"` |
| `attacker`, `defender`, `thrower`, `turn` | строки или `null` | идентификаторы ролей; `turn` — тот, чья очередь действовать |
| `table` | список | `{attack: "7H", defense: "10H"}`; `defense: null` — непобитая атака |
| `deck_count`, `discard_count` | целые | число карт в колоде и в бито; содержимое колоды не раскрывается |
| `trump` | код карты или `null` | козырная карта; `null` — козырей нет (6 игроков, колода 36) |
| `trump_suit` | строка или `null` | масть козыря: `spades`, `clubs`, `diamonds`, `hearts` |
| `trump_swapped` | bool | был ли обмен козыря |
| `bout` | целое | номер текущего кона (с 1) |
| `table_limit` | целое | максимум карт на столе в этом кону |
| `passed` | список id | кто уже спасовал в текущем окне подкидывания |
| `hand` | список кодов | **только карты получателя**, отсортированные по масти и достоинству |
| `finished` | список id | вышедшие игроки в порядке выхода |
| `legal_actions` | список действий | допустимые действия **именно получателя** в формате раздела 3 |
| `events` | список | последние 80 событий `{seq, type, player, message, data}`; `data` не содержит скрытых карт |
| `is_over` | bool | партия окончена |
| `you_finished` | bool | получатель уже вышел из игры |
| `fool`, `is_draw` | строка/null, bool | дурак и признак ничьей (осмысленны при `is_over`) |
| `result` | объект | присутствует только при `is_over`, см. `game_over` |

Коды карт: достоинство + масть. Достоинства: `6 7 8 9 T J Q K A` для колоды
36 и `2 3 4 5 6 7 8 9 T J Q K A` для колоды 52 (`T` — десятка). Масти:
`S` — пики, `C` — трефы, `D` — бубны, `H` — червы. Примеры: `"6S"`, `"TH"`,
`"AD"`. При разборе также принимается `"10H"`.

Пример `state` (сокращённо):

```json
{
  "you": "9f3a1c2b",
  "seq": 14,
  "phase": "defense",
  "attacker": "host-a1b2",
  "defender": "9f3a1c2b",
  "thrower": null,
  "turn": "9f3a1c2b",
  "table": [
    {"attack": "7H", "defense": "10H"},
    {"attack": "9C", "defense": "JC"},
    {"attack": "QD", "defense": null}
  ],
  "deck_count": 13,
  "discard_count": 0,
  "trump": "6S",
  "trump_suit": "spades",
  "bout": 2,
  "table_limit": 6,
  "hand": ["8S", "9S", "10S", "KD", "6H", "KH"],
  "legal_actions": [
    {"type": "defend", "card": "8S", "target": "QD"},
    {"type": "defend", "card": "9S", "target": "QD"},
    {"type": "defend", "card": "10S", "target": "QD"},
    {"type": "defend", "card": "KD", "target": "QD"},
    {"type": "take"}
  ],
  "is_over": false
}
```

События `events` имеют типы `attack`, `defend`, `transfer`, `take`, `pass`,
`swap_trump`, `bout_done`, `draw`, `finish`, `game_over`. Поле `seq` события —
сквозной номер для дедупликации при накоплении журнала в интерфейсе.

### `game_over`

```json
{
  "type": "game_over",
  "result": {
    "is_over": true,
    "fool": "9f3a1c2b",
    "fool_name": "Аня",
    "is_draw": false,
    "winners": ["host-a1b2"],
    "finished": ["host-a1b2"],
    "players": [
      {"id": "host-a1b2", "name": "Иван", "cards_left": 0, "finished": true},
      {"id": "9f3a1c2b", "name": "Аня", "cards_left": 4, "finished": false}
    ],
    "revealed_hands": {"9f3a1c2b": ["7C", "TH", "8D", "TH"]},
    "aborted": false,
    "reason": "finished"
  }
}
```

- При обычном завершении `revealed_hands` содержит карты дурака; при ничьей
  `is_draw: true`, `fool: null`, `revealed_hands: {}`.
- Сообщение приходит после последнего `game_state` (с `is_over: true`).
- При отключении игрока во время партии `result` выглядит так:

```json
{
  "is_over": true,
  "fool": null,
  "fool_name": null,
  "is_draw": false,
  "winners": [],
  "finished": [],
  "players": [{"id": "host-a1b2", "name": "Иван", "cards_left": 6}],
  "revealed_hands": {},
  "aborted": true,
  "reason": "player_disconnected",
  "message": "Игрок Аня отключился. Партия прервана."
}
```

Перед `game_over` остальным приходит системное сообщение `chat` с
`from: null`, `system: true`.

### `chat`

```json
{"type":"chat","from":"9f3a1c2b","name":"Аня","text":"Хорошая партия!",
 "system":false,"timestamp":"2026-12-27T18:45:01+00:00"}
```

`from` равен `null` у системных сообщений (`system: true`, имя обычно
`"Система"`). `timestamp` — UTC в ISO 8601.

### `error`

```json
{"type":"error","code":"illegal_action","message":"Сейчас вы не защищаетесь.","fatal":false}
```

Коды ошибок:

| Код | `fatal` | Причина |
| --- | --- | --- |
| `bad_message` | обычно да | не удалось разобрать сообщение/поле |
| `not_joined` | да | сообщение до `join` |
| `version_mismatch` | да | несовместимый `protocol` |
| `room_full` | да | в лобби уже 6 игроков |
| `game_in_progress` | да | попытка войти в идущую/завершённую партию |
| `already_joined` | нет | повторный `join` |
| `not_in_lobby` | нет | `ready`/`set_rules`/`start_game` не в лобби |
| `forbidden` | нет | действие не хозяину |
| `invalid_rules` | нет | невалидный объект `RuleVariant` |
| `cannot_start` | нет | меньше двух игроков или не все гости готовы |
| `not_in_game` | нет | `action` вне партии |
| `invalid_action` | нет | не удалось разобрать объект действия |
| `illegal_action` | нет | действие недопустимо правилами/не тем игроком |
| `empty_chat` | нет | пустое сообщение чата |
| `unknown_message` | нет | неизвестный `type` |
| `cannot_return_to_lobby` | нет | `back_to_lobby` не в фазе `finished` |
| `internal_error` | нет | непредвиденная ошибка обработки (подробности в лог) |

После ошибки с `fatal: true` сервер успевает отправить сообщение и закрывает
соединение.

### `player_left`, `room_closed`, `pong`

```json
{"type":"player_left","player_id":"9f3a1c2b","name":"Аня"}
{"type":"room_closed","reason":"host_closed","message":"Хозяин закрыл стол."}
{"type":"pong","t":123}
```

`player_left` рассылается оставшимся, если игрок отключился в фазе
`finished` (в лобби вместо него приходит обновлённый `lobby_state`; в партии
— `game_over` с `aborted`). `room_closed` получают все TCP-соединения и
хост-игрок при `stop()` сервера.

## 5. Диаграммы последовательности

### Вход в лобби

```text
Гость                                  Сервер (хозяин)
  | ---- TCP connect ----------------------> |
  | ---- join {name, version, protocol} ---> |
  | <--- joined {player_id, name, version} - |
  | <--- lobby_state {you=гость, ...} ------ |
  | <--- chat/... (если есть) -------------- |
  |                                          | ---> lobby_state (хозяину)
```

### Начало партии и ход

```text
Гость A                Сервер                 Гость B
  | --- ready {ready:true} --> |                    |
  | <-- lobby_state ----------- | --- lobby_state -> |
  |                            | <-- ready {true} -- |
  |                            | (хозяин: start_game)|
  | <-- start_game (рука A) ---|                    |
  | <-- game_state (view A) ---| --- start_game --->|
  |                            | --- game_state --->|
  | --- action {action} ------>|                    |
  |                            | game.apply(...)    |
  | <-- game_state (view A) ---| --- game_state --->|
  |                            | (если is_over)     |
  | <-- game_over {result} ----| --- game_over ---->|
```

### Отключение во время партии

```text
Гость A (обрыв TCP)            Сервер                 Гость B / хозяин
  | X ------------------------>|                          |
  |                            | phase = finished         |
  |                            |--- chat (system) ------->|
  |                            |--- game_over aborted --->|
  |                            |--- player_left --------->| (при необходимости)
  |                            | <--- chat / ping --------|
  |                            | <--- back_to_lobby ------| (хозяин)
  |                            |--- lobby_state --------->| (всем)
```

## 6. Политика состояний сервера

Сервер хранит `phase`: `"lobby"` → `"playing"` → `"finished"` → (по
`back_to_lobby`) `"lobby"`.

- `start_game` создаёт новый `Game.new(rules, ids_подключённых_в_порядке_рассадки,
  names, seed=secrets.randbits(64))` и рассылает персональные состояния.
- `action` применяется только от участника партии; состояние
  пересобирается для каждого подключённого игрока.
- После `game.is_over` сервер рассылает `game_over` и переходит в
  `"finished"`. Разрешены `chat`, `ping`, `back_to_lobby` (хозяин), `leave`.
- `back_to_lobby` сбрасывает готовность гостей, оставляет только подключённых
  игроков и рассылает `lobby_state`.
- При выходе гостя из лобби он удаляется из `_players`; при выходе во время
  партии — удаляется, партия прерывается, остальным уходит `game_over`.
- Сервер не перезапускается после `stop()`; для нового стола создаётся новый
  экземпляр `DurakServer`/`HostSession`.

## 7. Безопасность и ограничения

- Аутентификации, шифрования и защиты от подмены нет: модель угроз —
  доверенная локальная сеть.
- Сервер валидирует размер кадров, JSON, имена, правила, действия и текст
  чата. Он не доверяет клиентским `player_id`, ролям или `seq`: всё это
  определяется на сервере.
- Клиент не получает чужих рук, содержимого колоды или скрытых данных
  событий. `Game.view(player)` — единственный источник `game_state`.
- Чат не проходит rate-limit; сообщения ограничены 300 символами. При
  необходимости ограничение можно добавить на сервере без изменения
  протокола.
