# Ревью: исправления Stop, claim guard и тестов (2026-11-07)

## Контекст

Проект: `desktop_app/`, macOS-приложение на PyQt6 «Proteomics Assistant» с локальной моделью Ollama (`qwen3:14b`). Задание сессии описано в `desktop_app/docs/prompts/2026-11-07_stop-claimguard-tests-fixes.md`. Нужно было исправить ровно три проблемы, найденные аудитом. Работа строилась поверх незакоммиченных изменений прошлой сессии (`docs/prompts/2026-11-06_reliability-fixes-session.md`), их не откатывали. Ничего не закоммичено, сборка PyInstaller не запускалась.

Версии, на которых всё проверялось: Python 3.12.0, ollama-python 0.6.2, httpx 0.28.1, httpcore 1.0.9, h11 0.16.0. Машина: Apple M4 Pro, 24 GB.

Изменённые файлы (всё в `desktop_app/`, кроме двух последних):
- `src/proteomics_assistant/llm/ollama_client.py`
- `src/proteomics_assistant/llm/workers.py`
- `src/proteomics_assistant/llm/ollama_manager.py`
- `src/proteomics_assistant/sandbox/code_sandbox.py`
- `src/proteomics_assistant/sandbox/claim_guard.py`
- `src/proteomics_assistant/ui/main.py`
- `tests/test_reliability.py`
- `tests/README.md`
- `../AGENTS.md`, `../.claude/CLAUDE.md` (только строки про тесты)

В `git diff` также видны правки прошлой сессии: `ui/widgets.py`, `ui/restore_dialog.py`, `search/percolator_runner.py`, а в `ollama_client.py` текст промптов про «PSM vs peptide». В этой сессии они не трогались.

---

## Пункт 1. Stop мог навсегда оставить приложение занятым

### Что было
- `MainWindow._set_busy(False)` держит интерфейс занятым, пока в `_live_workers` есть живой поток. Это сделано специально, чтобы операции не накладывались.
- У клиента Ollama не было тайм-аута (`Timeout(None)`), а флаг отмены проверялся только при приходе чанка.
- Если сервер принял соединение и молчит, после Stop интерфейс оставался занятым бесконечно.
- Воспроизведение: скрипт `repro_stop.py` с сервером, который принимает соединение и не отвечает. До правки: через 8 с после Stop `busy=True`. После правки: `busy=False` через 0,06 с.

### Жизненный цикл запроса
1. Поток интерфейса создаёт worker (`CallableWorker` для маршрутизатора, `StreamChatWorker` для чата и объяснения результатов, `ToolChatWorker` для анализа) и вызывает `start()`.
2. Поток worker вызывает `stream_chat`, `chat_once` или `chat_with_tools`. Там создаётся новый `ollama.Client`, и поток блокируется в `recv()` сокета.
3. Stop: `MainWindow._on_cancel_clicked` вызывает `worker.cancel()` из потока интерфейса.
4. `cancel()` выставляет флаг `_cancelled` и вызывает `CancelToken.cancel()`, а тот делает `sock.shutdown(SHUT_RDWR)` для всех зарегистрированных сокетов.
5. `recv()` в потоке worker сразу возвращается с ошибкой. Исключение превращается в `RequestCancelled`, worker видит `self.cancelled` и ничего не испускает. `run()` завершается, Qt испускает `finished`, `_worker_finished` убирает поток из `_live_workers`, и интерфейс освобождается.

Проверено пробой перед выбором механизма: `client.close()` из другого потока **не** будит заблокированный `recv`, а `socket.shutdown` будит его сразу. `QThread.terminate()` не используется.

### Как устроено (`ollama_client.py`)
- `CancelToken` — потокобезопасный объект. Вызов `token()` возвращает `True` после отмены, поэтому токен же служит и `should_stop`.
- `_chat_chunks(should_stop, **kwargs)` создаёт для каждого запроса свой `ollama.Client(host=_host, transport=_GuardedTransport(state), trust_env=False, timeout=...)`. Клиент закрывается в `finally`.
- `_GuardedTransport` — наследник `httpx.HTTPTransport`, у которого **приватное поле `_pool` подменено** на `httpcore.ConnectionPool(network_backend=_GuardedBackend(state), max_connections=1, max_keepalive_connections=0)`. У публичного API httpx нет параметра `network_backend`.
- `_GuardedBackend.connect_tcp` после подключения регистрирует сокет в токене. Если токен уже отменён, поднимается `RequestCancelled` и подключения нет.
- `_GuardedStream.read` применяет свой лимит: до первых данных — `FIRST_CHUNK_TIMEOUT_S`, после — `CHUNK_GAP_TIMEOUT_S`.
- Ошибки: если запрос остановлен, любое исключение становится `RequestCancelled`. `httpx.TimeoutException` становится `ModelTimeout("Model request timed out: ...")`.
- `stream_chat`, `chat_once` и `chat_with_tools` принимают `should_stop`. Внутри они всегда используют потоковую передачу, чтобы запрос можно было прервать.
- `unload_model` и pull/list в `ollama_manager` **не менялись**: они идут через старый `_client` без тайм-аута. Скачивание модели не должно получать тайм-аут чата.

### Тайм-ауты
Это модульные константы, тесты подменяют их через `patch.object`.

| Константа | Значение | Обоснование |
|---|---|---|
| `CONNECT_TIMEOUT_S` | 5 с | Сервер локальный |
| `WRITE_TIMEOUT_S` | 60 с | Отправка большого контекста |
| `FIRST_CHUNK_TIMEOUT_S` | 600 с | Холодная загрузка (~9 GB, 10–30 с) + промпт на 16k токенов (~160 с при ~100 ток/с) + tool call, который Ollama буферизует до полного разбора (~1,5k токенов при ~8 ток/с ≈ 190 с), с запасом ~1,5× |
| `CHUNK_GAP_TIMEOUT_S` | 300 с | Tool call может начаться после текста, и тогда снова долго нет чанков |

**Это оценка, а не замер.** Ollama отправляет заголовки вместе с первым чанком, поэтому лимит «первого чанка» покрывает всё ожидание до него.

### Ошибка тайм-аута
`ollama_manager.describe_failure` узнаёт маркер `"model request timed out"` и показывает: «The local model server (Ollama) did not answer in time, so the request was ended.» Сообщение проходит через существующие `_on_router_failed` и `_on_chat_failed`.

### Workers (`workers.py`)
- `CancellableMixin.__init__` создаёт `self._cancel_token`, а `cancel()` дополнительно вызывает `self._cancel_token.cancel()`.
- Токен передаётся как `should_stop`:
  - во все вызовы модели;
  - в маршрутизатор через `CallableWorker(pass_should_stop=True)`;
  - в повторный запрос claim guard;
  - в `code_sandbox.run_code`.

### Sandbox (`code_sandbox.py`)
- Новая функция `_run_subprocess`: `Popen` плюс опрос `communicate(timeout=0.1)` и проверка `should_stop()`. При отмене процесс получает `kill()`.
- `run_code(..., should_stop=None)` при отмене возвращает `_fail("the run was cancelled by the user before it finished")`, без stdout и `files_written`.
- Профиль `sandbox-exec`, список разрешённых импортов и лимит 30 с не менялись.

### `main.py`
- `closeEvent`, ветка без поиска: при ответе «Yes» каждому живому worker вызывается `cancel()` и `wait(3000)`, затем `event.accept()`. Ветка «идёт поиск» и `_quit_during_search` не менялись.
- `_on_cancel_clicked`: найдена гонка. Поток теперь может завершиться сразу после `cancel()`, до того как к нему подключится `finished`, и тогда он навсегда оставался в `_cancelled_threads`. Исправление: из `_cancelled_threads` поток теперь убирает `_worker_finished`, а отдельный lambda-обработчик удалён.

### Измерения
Реальный `MainWindow`, реальные workers, реальный ollama/httpx и локальный HTTP-сервер `FakeOllama`. Время от Stop до момента, когда интерфейс снова доступен:

| Фаза | Время |
|---|---|
| Маршрутизация | 0,019 с |
| Обычный чат | 0,019–0,035 с |
| Чат с инструментами (ожидание модели) | 0,018–0,035 с |
| Чат с инструментами (выполнение в sandbox) | 0,047 с |
| Повторный запрос claim guard | 0,017 с |
| Объяснение результатов | 0,032 с |

Тест требует меньше 2 с.

---

## Пункт 2. Claim guard был ослаблен

### Что было
Старая проверка отмечала имя файла, только если перед ним стояло слово вроде «saved» или «created». Поэтому проходили выдумки вроде «Here is the plot: missing.png» и «I previously saved missing.csv». При этом:
- честное «I couldn't save missing.csv» считалось нарушением;
- абсолютный путь к файлу, реально записанному в этом ходе, не совпадал с относительным.

### Решение пользователя: строгий allowlist
`find_violations(text, written_this_turn, known=KnownFiles(work_dir, analysis_file, source_paths))`. `KnownFiles` строится только из состояния приложения, никогда из текста модели:
- `ToolChatWorker` передаёт `work_dir=self.run_dir` и `source_paths=self.read_paths`;
- `analysis_file=self.analysis_file` — новый параметр `ToolChatWorker`;
- `main._on_router_result` передаёт `str(Path(run_dir) / active_file)`.

### Правила

| Упоминание `.csv` / `.png` / `.jpg` / `.jpeg` (просто имя, в кавычках, в backticks, путём, в Markdown-ссылке) | Итог |
|---|---|
| Записан в этом ходе: имя, `./имя`, абсолютный путь внутри `work_dir` (и `abspath`, и `realpath`) | OK |
| Просто имя при двух записанных файлах с таким именем в разных подпапках | Нарушение |
| Полный путь к одному из них | OK |
| Выбранный файл: абсолютный путь, `realpath` или имя | OK |
| Существует в `work_dir` или в зеркалируемой папке/файле из `source_paths` | OK |
| Известный файл, не записанный в этом ходе, описан как saved/created/generated/written/exported/stored (правило 2) | Нарушение |
| То же, но простое упоминание | OK |
| «I previously saved X» | OK, только если X существует |
| Неизвестное имя | Нарушение |
| Неизвестное имя, **каждое** упоминание которого — в явном отказе или сбое сохранения | Не нарушение |
| Путь с `..` | Нарушение (всегда, даже если путь попадает внутрь) |
| Абсолютный путь вне разрешённых папок | Нарушение |
| Symlink, `realpath` которого выходит за `work_dir` и `source_paths` | Нарушение |

Правила для Markdown-таблиц (2+ строки `|...|`) и для `![alt](...)` **не менялись**.

### Политики
- **Отрицания.** Распознаются: `not`, `never`, `no`, `cannot`, `unable to`, `fail(ed/s) to`, любые `...n't` (couldn't, wasn't, didn't, can't, won't, isn't, weren't, hasn't, haven't), «was not able to». Также после имени: «X failed», «X could not be saved». Имя, которое упомянуто только в таких фразах, не отмечается, чтобы честный отчёт о сбое не заменялся. Если то же имя ещё раз упомянуто без отрицания, это нарушение.
- **Регистр.** Учитывается всегда. Существование проверяется по каждому элементу пути через `os.listdir`, потому что `os.path.exists` на нечувствительном к регистру APFS сказал бы «да» и для `Full_Table.csv`.
- **Symlink зеркала.** `working_dir_for` создаёт зеркало-папку со ссылками на настоящие файлы пользователя. Такая ссылка известна, потому что её `realpath` лежит в `source_paths`. Любой другой symlink наружу — нет. Большие деревья не обходятся: проверяются только упомянутые имена.

### Повторный запрос к модели (`ToolChatWorker._request_correction`)
- В сообщение добавлены «The user's selected file is: X.» и фраза «Only name files from that list, the selected file, or files that really exist in the analysis folder, without claiming those were newly saved.»
- По-прежнему делается одна попытка исправления. Если модель снова называет несуществующий файл, показывается готовое сообщение от кода: «Files actually saved this turn: ...».
- Docstring в начале `claim_guard.py` переписан: проверка — это «ограниченные английские эвристики + allowlist по файловой системе», а не понимание языка.

---

## Пункт 3. Тесты не запускались стандартным способом

### Что было
- `python3 -m unittest tests.test_reliability` падал с ошибкой: пакет `tests` из site-packages перекрывает локальную папку, а `tests/__init__.py` нет.
- `TEMP_ROOT` был жёстко прописан на временную папку конкретной сессии.

### Что сделано (`tests/test_reliability.py`)
- `SRC_DIR = Path(__file__).resolve().parents[1] / "src"` добавляется в `sys.path`. До импорта Qt выполняется `os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")`.
- Discover с `-s tests` импортирует модуль как `test_reliability` верхнего уровня, поэтому конфликта с пакетом `tests` из site-packages нет. `__init__.py` не добавлялся.
- `TEMP_ROOT = tempfile.mkdtemp(prefix="pa_tests_")`, удаляется через `atexit`.
- До импорта `ui.main` `paths._location` подменяется так, что все стандартные папки Qt (data, cache, home → logs, Documents → проект по умолчанию) уходят в `TEMP_ROOT/app_locations/<kind>`. Это нужно, потому что `main.ANALYSIS_STATE_PATH = paths.data_dir() / ...` вычисляется при импорте, а `data_dir()` создаёт папку.
- `ollama_client.set_host(DEAD_HOST)` направляет запросы на заведомо закрытый локальный порт. Запрос, для которого тест забыл заглушку, получает «connection refused», а не уходит в настоящий Ollama.
- Заглушки `specollate_runner` и `proteorift_runner` сохранены, чтобы не создавался `./output_dir`.
- У `ControlledWorker` появился `wait()`, потому что новый `closeEvent` его вызывает.

### Команды
Обе запускаются из `desktop_app/`:
```
python3 -m unittest discover -s tests -v
python3 tests/test_reliability.py
```
`PA_TEST_TIMINGS=1` печатает время Stop по фазам. Команда добавлена в `../AGENTS.md` (два места) и `../.claude/CLAUDE.md`. В `CLAUDE.md` фразы «There's no test suite» на самом деле не было, туда команда только добавлена. `tests/README.md` обновлён.

### Результат
- `Ran 56 tests in 12.725s — OK`: 29 старых и 27 новых.
- `compileall` проходит.
- Прямой запуск файла: тоже 56, OK.

### Проверка изоляции
- Снимок `(mtime_ns, size, путь)` до и после прогона: `~/Library/Application Support/ProteomicsAssistant` (без `ollama/` и `crux/`), `~/Library/Caches/ProteomicsAssistant`, `~/Library/Logs/ProteomicsAssistant`, `desktop_app/` (верхний уровень, `src/`, `tests/`, `output_dir/`). 156 записей, `diff` пустой.
- `pa_tests_*` после прогона не осталось.
- `desktop_app/output_dir` существовал до сессии (создан 6 ноября, 01:09). Время изменения не поменялось, новых `output_dir` нет.
- `~/Documents/ProteomicsAssistant` снимком **не** проверялся: обход зависал, вероятно из-за защиты доступа macOS. Подмену пути проекта подтверждает только `IsolationTests`.

### Изменённые старые тесты
Причина у всех одна: решение о строгом allowlist сделало ссылку на несуществующий файл нарушением.

| Тест | Что изменено |
|---|---|
| `GuardTests.test_references_and_creation` | `results.csv`, `previous/plot.png` и `input.csv` созданы реально; «Would you like me to save missing.csv?» заменено на тот же вопрос про существующий `offer.csv`. Негативные случаи проверяются и с `KnownFiles`, и без него |
| `ToolTests` (`test_correction_is_bounded`, `test_real_qthread_offline`, `test_round_limit_transient`, а также остальные, где был `TEMP_ROOT`) | Работают в собственной временной папке с реальными `input.csv` и `results.csv` |

Утверждения не ослаблялись.

### Новые тесты

**`ClientTests`** — `ollama_client` против `FakeOllama` (настоящий сокет, NDJSON с chunked-кодировкой):
- Отмена висящего запроса меньше чем за 1 с, сервер видит закрытие соединения.
- Уже отменённый токен не подключается.
- Медленный корректный поток не обрывается: лимиты 0,6 с при паузах 0,3–0,35 с и общем ответе около 2,5 с.
- Длинный ответ (3000 чанков) и tool call.
- `ModelTimeout` для первого чанка и для паузы с правильным текстом `describe_failure`.

**`LiveStopTests`** — реальный `MainWindow` и workers. Stop в каждой фазе, после каждого Stop проверяется:
- меньше 2 с;
- кнопка Send видна, Stop скрыт, индикатор остановлен;
- нет сообщения об ошибке;
- история и `pending_target_note` откатились;
- соединение закрыто;
- следующее сообщение работает, и от старого запроса ничего не приходит.

Плюс в этом же классе: одна ошибка при тайм-ауте (первый чанк, пауза), одна ошибка при «connection refused», медленный ответ доходит целиком.

**`QuitTests`** — подпроцесс с `MainWindow`: закрытие окна после Stop и без Stop. Код выхода 0, после закрытия запущенных потоков 0.

**`SandboxCancelTests`** — реальный `sandbox-exec`: бесконечный цикл, отмена через 1 с, возврат меньше чем за 3 с, `ok=False`, нет частичного вывода и `files_written`. Обычный запуск по-прежнему работает.

**`StrictGuardTests`** — все примеры из задания:
- 7 выдумок из аудита, `Saved: missing.csv`, `[table](missing.csv)`, неизвестное имя рядом с известным;
- известные имена: выбранный файл, старый файл, записанный файл как имя / `./имя` / абсолютный путь / `realpath`, «previously saved»;
- правило 2;
- 8 вариантов отрицания;
- `../outside.csv`, абсолютный путь снаружи, symlink наружу, ссылка зеркала на файл и на папку, одинаковые имена в двух подпапках;
- регистр;
- Markdown-правила.

**`GuardWorkerTests`** — сквозная проверка через `ToolChatWorker`:
- корректный ответ — повторного запроса нет;
- выдумка — ровно один повторный запрос, в инструкции есть выбранный файл;
- повторная выдумка — готовое сообщение от кода.

**`IsolationTests`** — все пути приложения внутри `TEMP_ROOT`, хост — закрытый порт.

---

## Что НЕ исправлено и не проверено

1. **Настоящий Ollama не запускался.** Время Stop с реальной моделью и реальная длительность холодной загрузки и разбора 16k-контекста не измерены. Тайм-ауты — оценка.
2. **Утечка в прошлой сессии.** До изоляции тестов один запрос (повторный запрос claim guard из `test_real_qthread_offline`) ушёл в настоящий Ollama пользователя на 127.0.0.1:11434 без согласия. Теперь это закрыто через `DEAD_HOST`.
3. **Зависимость от приватного API.** Механизм Stop подменяет `httpx.HTTPTransport._pool`. После обновления httpx или httpcore он может сломаться. Тесты с `FakeOllama` это поймают, но версии нигде не зафиксированы.
4. **`closeEvent` ждёт каждый worker до 3 с.** Если worker не вернётся за это время, Qt может аварийно завершить процесс. С новым механизмом такого не наблюдалось, но гарантии нет.
5. **Поиск по-прежнему нельзя остановить.** Кнопка Stop для поиска не появляется. Это не входило в задачу.
6. **`unload_model` и `ollama_manager`** (pull, list, health) остались без тайм-аута — намеренно.
7. **Sandbox.** Проверено время возврата и отсутствие частичного вывода. Что процесс внутри `sandbox-exec` действительно умер, а не осиротел, отдельно не проверялось. Безопасность sandbox не усиливалась (вне задачи).
8. **Ограничения claim guard:**
   - только английские шаблоны формулировок; нестандартное отрицание может стать нарушением, необычная формулировка «сохранения» — пройти;
   - проверяются только `.csv`, `.png`, `.jpg`, `.jpeg`, а `.tsv`, `.txt`, `.json`, `.pdf` — нет;
   - пути с пробелами распознаются только в кавычках или backticks;
   - фраза об отказе с неизвестным именем специально не отмечается, то есть модель может назвать несуществующий файл внутри фразы «I couldn't save X».
9. **Регистр.** Строгая проверка может отметить правильный по смыслу ответ, если модель написала имя в другом регистре.
10. **`~/Documents/ProteomicsAssistant`** не проверялся снимком до и после.
11. **Не тестировались:** собранное `.app`, полный поиск, настоящий Crux, окна start/setup.
12. **Вне задачи и не трогались:** пункт 7 аудита (размер контекста), ссылки в `MarkdownView`, упаковка.
13. Отсутствие всех возможных ошибок не утверждается.

---

## Задание для проверяющего

1. Прочитать `git diff` по перечисленным файлам. Убедиться, что в этой сессии нет правок вне трёх пунктов, особенно в тексте промптов `ollama_client.py`, в `percolator_runner.py` и в профиле sandbox.
2. Запустить `python3 -m compileall -q src scripts run.py` и `python3 -m unittest discover -s tests -v` из `desktop_app/`. Ожидается 56 тестов, OK.
3. Проверить `_chat_chunks`, `_GuardedTransport`, `_GuardedBackend` и `CancelToken`: нет ли гонки между `cancel()` и `_register()` и не утекают ли сокеты.
4. Проверить `_on_cancel_clicked` и `_worker_finished` в `main.py`: не остаются ли потоки в `_cancelled_threads` и `_live_workers`.
5. Проверить `claim_guard._Resolver`: обход через `..`, symlink, абсолютные пути и регистр.
6. Решить, приемлемы ли значения тайм-аутов, или сначала их нужно замерить на реальной модели (с согласия пользователя).
7. Перечислить найденные проблемы с файлом и строкой, отдельно — что подтверждено запуском, а что выведено из чтения кода.
