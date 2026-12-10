# Proteomics Assistant — session report

Дата: 2026-09-18 — 2026-09-24
Проект: `/Users/kendrickcharka/Desktop/Professor_Lab_Task`

Это полный отчёт по всей работе за сессию: от первой попытки Langflow-компонента до собранного `.app` для macOS. Пишется для двух целей — чтобы я (Claude) мог перечитать контекст в будущих сессиях, и чтобы у вас был независимый обзор проделанного.

---

## 1. С чего начали: Langflow-компонент (устарело)

Первая версия задачи — кастомный компонент `SpeCollateComponent` для Langflow (`custom_build.py`, `smart_router.py`, `specollate.py` и т.д. в корне проекта), который должен был:
- принимать `.mgf` и `.fasta` файлы через `FileInput`,
- обходить блокировку Langflow Playground на загрузку `.mgf` через чат,
- запускать `specollate.SpeCollateSearch` и фоллбечиться на `search_with_sample_data()`.

**Эта ветка работы устарела** и была отложена в пользу отдельного desktop-приложения (см. ниже), потому что ограничение Langflow Playground на типы файлов в чате оказалось несовместимо с задачей "пользователь просто прикрепляет файлы в чат".

Важная находка из этой фазы, которая осталась актуальной: файл `specollate.py` в корне проекта **перекрывал** реальный pip-пакет `specollate` при импорте из этой же директории (циклический импорт). Переименован в `specollate_scratch_test.py`, чтобы больше не путать интерпретатор.

---

## 2. Пивот: standalone desktop-приложение

### Требование пользователя
Полноценное приложение (не Langflow-обёртка): чат с локальной LLM (Qwen через Ollama), которое:
1. Понимает по контексту, когда пользователь хочет запустить SpeCollate-поиск (LLM только **классифицирует намерение**, не пишет и не запускает код сама).
2. При намерении — показывает в чате карточку с двумя полями загрузки (`.mgf`, `.fasta`), а не блокируется ограничениями веб-чата Langflow.
3. Запускает SpeCollate **детерминированным фиксированным кодом**, не сгенерированным LLM.
4. Результат (JSON: success/device/execution_time/output_dir/generated_files) передаётся LLM для дружелюбного объяснения пользователю.

### Архитектурные решения (подтверждены пользователем)
- **GUI**: PyQt6 (нативное окно, без веб-технологий).
- **LLM**: чистый Python + Ollama, **без Langflow/lfx** под капотом.
- **Клиент Ollama**: официальный python-пакет `ollama` (не сырой HTTP).
- **Память диалога**: только в рамках сессии (`self.history` + `self.context` в `MainWindow`), без персистентности между запусками — осознанный выбор для старта.
- **Модель**: `qwen2.5:14b-instruct` (тег подтверждён через `ollama list` на машине пользователя).

---

## 3. Структура приложения (`desktop_app/`)

| Файл | Роль |
|---|---|
| `main.py` | `MainWindow` — чат, история, роутинг между обычным чатом и SpeCollate-флоу |
| `ollama_client.py` | Обёртка над `ollama.chat()` — стриминг, системные промпты (chat / router / result-explain) |
| `router.py` | `wants_specollate()` — LLM классифицирует намерение (ДА/НЕТ), не пишет код |
| `specollate_runner.py` | Детерминированный вызов `SpeCollateSearch` — единственное место, где реально запускается поиск |
| `specollate_patch.py` | Monkey-patch поверх pip-пакета `specollate` для экономии RAM (см. §5) |
| `pin_analysis.py` | Детерминированный target-decoy competition/FDR-анализ `target.pin`/`decoy.pin` (см. §5.1) — единственный источник чисел для result-explain промпта |
| `widgets.py` | `ChatBubble`, `UploadCard` (карточка с двумя полями загрузки + sample-data кнопка), `BusyIndicator` |
| `workers.py` | `CallableWorker`, `StreamChatWorker` — фоновые `QThread`, чтобы не блокировать UI |
| `ollama_manager.py` | Для packaged-версии: находит/запускает bundled Ollama-бинарник, тянет модель с прогрессом |
| `setup_window.py` | Экран первого запуска (для packaged-версии): прогресс-бар скачивания модели |
| `app_launcher.py` | Entry point для PyInstaller: `SetupWindow` → `MainWindow` |

Запуск в dev-режиме:
```bash
cd /Users/kendrickcharka/Desktop/Professor_Lab_Task/desktop_app
python3 main.py
```

---

## 4. Находки и баги в реальной библиотеке `specollate`

Всё найдено чтением исходников pip-пакета (`site-packages/specollate/`), не документацией — библиотека почти без документации.

1. **`mgf_dir` и `peptide_db` — это директории, не файлы.** `SpeCollateSearch.search()` сканирует директорию на `*.mgf` / `*.fasta` (`verify_in_dir`). ТЗ-шаблон, который передавали изначально, передавал пути к файлам напрямую — это упало бы с `AssertionError`. Исправлено: каждый выбранный файл копируется в свою изолированную temp-директорию (`_stage_single_file`) перед запуском.
2. **Пептидная база поддерживает только `.fasta`.** Несмотря на то что изначальное ТЗ упоминало `.txt`/`.csv`, библиотека матчит только `f.split('.')[-1] == "fasta"` — остальное просто не найдётся (`assert len(files) > 0` упадёт). UI ограничен только `.fasta`.
3. **`MPS Invalid buffer size` crash.** На больших датасетах Metal-backend упирается в лимит на размер одного GPU-буфера (не про размер модели — модель маленькая, ~LSTM на 512-dim). Добавлен автоматический фоллбэк: при этой конкретной ошибке — retry на CPU (`_run_with_mps_fallback` в `specollate_runner.py`).
4. **`generated_files` мог врать.** `OUTPUT_DIR` (`~/Downloads/specollate_test`) переиспользуется между запусками — при упавшем прогоне в списке "сгенерированных файлов" попадали файлы от прошлого успешного прогона. Исправлено: фильтр по `mtime >= start_time` текущего запуска.
5. **`estimate_runtime_bucket`** — изначально была точная оценка в минутах/часах на основе неоткалиброванной формулы (`spectra_count × peptide_count × произвольная_константа`). Пользователь поймал абсурдную оценку "~12.6h" и указал, что это нечестно. Заменено на грубую качественную градацию (small/medium/large dataset) с явной оговоркой "unbenchmarked guess".

---

## 5. Оптимизация памяти (`specollate_patch.py`)

Пользователь просил: memmap для спектров, отказ от накопления в RAM, потоковую запись на диск, чтобы держать в памяти максимум один батч.

**Механизм**: monkey-patch — переопределение атрибутов уже импортированных модулей библиотеки (`specdataset.SpectralDataset = MemmapSpectralDataset` и т.д.) **в рантайме**, без правки файлов пакета на диске. Работает, потому что `search.py` внутри библиотеки обращается к этим классам/функциям через атрибут модуля **на каждый вызов**, а не хранит ссылку с момента импорта. `apply(scratch_dir)` в `specollate_patch.py` — единственная функция, которая выполняет сами presvoim-присваивания; вызывается в `specollate_runner.py` перед каждым запуском поиска.

Три патченные точки:

1. **`MemmapSpectralDataset`** (замена `SpectralDataset`) — вместо чтения всех `.npy`-файлов спектров в один Python-список сразу в `__init__`, хранит только пути и грузит каждый спектр лениво (`np.load(path, mmap_mode="r")`) в `__getitem__`.
2. **`streaming_run_model`** (замена `dbsearch.runModel`) — вместо накопления эмбеддингов через растущий `torch.cat` (O(n²), полностью в RAM к концу), пишет каждый батч сразу в предаллоцированный `numpy.memmap`-файл на диске. `.detach().cpu().numpy()` явно на каждый батч + `torch.mps.empty_cache()`/`torch.cuda.empty_cache()` после каждой итерации.
3. **`CachedPeptideDataset`** (замена `PeptideDataset`) — `pep_ds` и `dec_ds` создаются от одного и того же fasta-пути; оригинал парсил файл с нуля дважды. Патч кэширует результат парсинга по пути к файлу — decoy-датасет переиспользует, а не перечитывает.

**Реальный найденный баг при первой попытке патча**: decoy- и target-пептиды оба вызываются с `in_type="peps"` (одна и та же строка), а имя memmap-файла в первой версии патча строилось только из `in_type` → второй вызов (decoys) перезаписывал файл первого (targets), и `target.pin`/`decoy.pin` в результате совпадали. Исправлено: имя файла включает `uuid.uuid4().hex`, уникальный на каждый вызов.

**Валидация**: сравнение `target.pin`/`decoy.pin` (число строк + сумма колонки `SNAP`) до и после патча на sample data, на CPU (для детерминизма). После фикса — точное совпадение с baseline (`135.130028` / `134.913587`).

**Что осталось непропатченным осознанно**: `PeptideDataset` всё ещё держит списки пептидных строк целиком в RAM (переменная длина — не мапится напрямую в fixed-shape memmap без отдельного этапа предобработки, решили не делать). Два датасета (target + decoy) одновременно нужны алгоритму поиска — их совместное присутствие в памяти не баг, а необходимость.

**Эффект**: memory-leak конкретно устранён, но общее время выполнения не изменилось (не было целью) — узкое место реальных прогонов оказалось GPU-диспатчем LSTM на MPS (рекуррентная архитектура, много мелких последовательных GPU-команд), не подготовкой данных на CPU. Поэтому `num_workers` в DataLoader сознательно не трогали — низкая ожидаемая польза, к тому же эти DataLoader'ы создаются inline внутри `.search()`, а не в отдельной патчибельной функции.

### 5.1 Анализ результатов поиска (`pin_analysis.py`)

До этого момента LLM на шаге result-explain получала только служебный JSON (`success`/`device`/`execution_time`/`generated_files`) — сами результаты поиска (`target.pin`/`decoy.pin`, percolator PIN-формат) никак не анализировались, хотя число строк в них — не то же самое, что число идентифицированных пептидов (SpeCollate хранит несколько кандидатов на спектр).

`pin_analysis.analyze(target_path, decoy_path)` детерминированно считает target-decoy competition: для каждого спектра берёт лучшего кандидата с каждой стороны (target/decoy), затем считает running FDR и q-value по мере снижения порога скора, и возвращает готовый словарь — `confident_target_ids` на 1%/5%/10% FDR, `unique_peptides`/`unique_proteins`, `charge_state_distribution`, `peptide_length`, `score_distribution` (mean/median/min/max SNAP отдельно для target и decoy — добавлено по запросу пользователя, чтобы LLM могла объяснить *почему* мало/ноль confident ID, а не просто пересказывать текстовый warning), и текстовые `warnings`.

Интеграция: `specollate_runner._build_result()` вызывает `analyze()` сразу после успешного поиска (когда известны `output_dir`/`target.pin`/`decoy.pin`) и добавляет результат под ключом `"pin_analysis"`, не трогая остальные поля; при `FileNotFoundError`/`ValueError` (нет файлов или битый формат) — просто не добавляет ключ, без падения. `ollama_client.RESULT_EXPLAIN_SYSTEM_PROMPT` теперь строится один раз при импорте из `pin_analysis.RESULT_EXPLAIN_SYSTEM_PROMPT + PIN_GLOSSARY` (статичные константы, не пересобираются на каждый вызов).

Проверено на `run_specollate_sample()`: реальный прогон дал `confident_target_ids: 0` на всех уровнях FDR — распределения SNAP у target и decoy почти совпадают (mean 0.8431 vs 0.8398, decoy max даже выше target max), т.е. модель не может отличить настоящие совпадения от случайных на этом крошечном sample-датасете (97 пептидов, 195 спектров). Это ожидаемо для встроенного sample-набора (нужен только для проверки пайплайна end-to-end, не для содержательного эксперимента), а не баг подсчёта. LLM (Qwen) корректно объяснила это пользователю простым языком, взяв `confident_target_ids`/`reported_at_q_value` как заголовок, без выдумывания цифр и без показа сырого JSON.

---

## 6. Сборка `.app` для macOS (PyInstaller)

Решение пользователя: сначала только macOS `.app`, Windows `.exe` — потом (после личной проверки этой версии). Ollama-бинарник вшит внутрь приложения и запускается как подпроцесс (не системный сервис). Модель скачивается при первом запуске через `ollama pull`, с прогресс-баром.

### Финальная команда сборки
```bash
cd desktop_app
python3 -m PyInstaller \
  --name "ProteomicsAssistant" \
  --windowed --onefile \
  --add-data "resources/ollama_bin:ollama_bin" \
  --collect-all specollate --collect-all torch \
  --collect-all huggingface_hub --collect-all ollama \
  --exclude-module PyQt5 --exclude-module PySide2 --exclude-module PySide6 \
  --exclude-module nltk \
  --noconfirm app_launcher.py
```

Результат (после фикса №7 ниже, universal-бинарники): `desktop_app/dist/ProteomicsAssistant.app` ~595MB, `.zip` ~592MB (выросло с ~456MB/~465MB — рост меньше ожидаемого, т.к. PyInstaller сжимает `.metallib`-файлы MLX очень эффективно). До фикса №7 сборка использовала отдельные `--add-binary` на Homebrew-бинарники — именно эта более ранняя, более лёгкая версия и вызвала баг №7. Проверено локально (macOS 15.5, Apple Silicon): при остановленном системном Ollama-сервисе (`brew services stop ollama`, чтобы гарантированно заставить приложение поднять именно свой бандленный бинарник, а не переиспользовать чужой) `.app` сам поднял `ollama serve` из `_MEI.../ollama_bin/ollama`, определил GPU через Metal ("Apple M4 Pro"), и реальный `/api/chat`-запрос отработал без падения.

### Проблемы, с которыми столкнулись, по порядку

1. **`pathlib` backport (pip-пакет, не stdlib)** блокировал запуск PyInstaller целиком ("obsolete backport... incompatible"). Тянулся транзитивно через `pyxnat` (не наш пакет). Удалён из окружения (`pip uninstall pathlib`) — безопасно, т.к. stdlib `pathlib` работает независимо.
2. **Конфликт PyQt5 vs PyQt6.** `pandas` тянет `PyQt5` как опциональную extra-зависимость (для clipboard). PyInstaller отказывался собирать оба Qt-биндинга разом. Исправлено: `--exclude-module PyQt5 --exclude-module PySide2 --exclude-module PySide6`.
3. **Краш от `nltk`.** PyInstaller подтянул `nltk` (транзитивно, мы его не используем нигде), а его runtime-hook падал с `NameError` при импорте `scipy.stats` (несовместимость версий). Исправлено: `--exclude-module nltk`.
4. **Тот же `NameError` в `scipy.stats` вернулся через другой путь импорта** (`specollate` → `sklearn.preprocessing` → `scipy.stats`). Корень — баг в самом файле `site-packages/scipy/stats/_distn_infrastructure.py`: код очистки временных переменных (`for obj in [s for s in dir() if s.startswith('_doc_')]: exec('del '+obj); del obj`) использует `dir()` внутри list comprehension, которая под PyInstaller-фризом исполняется с несовпадающими `globals`/`locals` → список получается пустым → `del obj` падает, потому что `obj` не был создан. **Исправлено прямой правкой файла в `site-packages`** (после явного разрешения пользователя, т.к. auto-mode классификатор блокирует правки вне проекта) — убрана только финальная избыточная строка `del obj`; проверено, что `scipy.stats`/`sklearn.preprocessing` работают нормально после правки.
5. **Ложная тревога: "окно не появляется".** После фикса scipy собранный `.app` запускался без крашей, но ни `screencapture`, ни `osascript`/System Events (Accessibility API) не видели окна — 0 окон, пустой скриншот. Долгая диагностика (minimal PyQt6 test app, `--onedir` vs `--onefile`, unified log через `log show`, прямое чтение Window Server через `Quartz.CGWindowListCopyWindowInfo`) показала: окно **реально существует** в системе с нормальными координатами/alpha, но с флагом `kCGWindowSharingState: 0`, блокирующим внешний захват. **Причина оказалась проще**: у используемых инструментов (Terminal/Claude Code) просто не было прав на Screen Recording / Accessibility для стороннего приложения — пользователь подтвердил, что окно у него на экране открывается нормально. Это не баг сборки.
6. **`llama-server binary not found` у другого пользователя (реальный баг, не ложная тревога).** Современный Ollama (0.32.x) — не один бинарник: `ollama` — это оркестратор/API-сервер, а реальный инференс делает отдельный бинарник `llama-server` (llama.cpp), который лежит рядом в `lib/ollama/llama-server`. Изначально в `--add-binary` копировался только сам `ollama` (31MB) — без `lib/ollama/`. На машине разработчика баг не проявлялся, потому что почти всегда был запущен свой Homebrew Ollama, и `ensure_server_running()` просто переиспользовал его (`_is_server_up()` возвращал True сразу) — путь кода с запуском *своего* bundled-бинарника ни разу не был реально протестирован до передачи файла другому человеку. У получателя своего Ollama не было — запустился наш бандл, попытался поднять модель и упал: `llama-server binary not found (status code: 500)`. Исправлено: добавлены `--add-binary` для `resources/ollama_bin/lib/ollama/llama-server` и `llama-quantize` (+16MB), с сохранением относительной структуры путей, которую `ollama` ищет сам относительно своего расположения. Проверено двумя способами: (a) бандл поднят на изолированном порту (`OLLAMA_HOST=127.0.0.1:11499`) и получен реальный ответ модели ("OK") через `/api/chat`; (b) подтверждено, что оба файла физически присутствуют внутри распакованного `.app` (`_MEI.../ollama_bin/lib/ollama/llama-server`) с правами на исполнение.

7. **`abort trap` (SIGABRT) у коллеги на macOS 14.5, реальный баг, подтверждён crash-репортом.** После фикса №6 приложение у другого тестировщика запускалось, но падало на первом же сообщении чата: `Could not reach the model: llama-server process has terminated: signal: abort trap (status code: 500)`. Первая гипотеза (не скачалась/повредилась модель) была отброшена: колонка `is_model_present()` действительно не проверяет целостность файла (только присутствие в `ollama list`), это отдельный реальный пробел, но не причина этого конкретного краша. Настоящую причину дал файл `~/Library/Logs/DiagnosticReports/llama-server-*.ips`, который macOS сама сохраняет при падении по сигналу — пользователь прислал его напрямую. Ключевое поле:
   ```
   "termination": {
     "reasons": ["Symbol not found: _OBJC_CLASS_$_MTLResidencySetDescriptor",
                 "Referenced from: llama-server (built for macOS 15.0 which is newer than running OS)",
                 "Expected in: /System/Library/Frameworks/Metal.framework/.../Metal"]
   }
   ```
   dyld отказывался запускать процесс ещё до старта (`"terminated at launch"`) — символ `MTLResidencySetDescriptor` (Metal API, появился в macOS 15) отсутствует в Metal.framework у получателя (macOS 14.5). Проверено через `otool -l lib/ollama/llama-server`: `minos 15.0`. Причина — бинарник был взят из **Homebrew**-инсталляции (`brew install ollama`), а Homebrew ставит "бутылку", собранную под конкретную версию macOS хоста (в моём случае — Sequoia 15.5), с жёстко зашитым минимумом `15.0`. Это годится только для машин ≥ macOS 15, что не было учтено при первой сборке.
   **Исправление:** вместо Homebrew-бинарников скачан официальный релиз с `github.com/ollama/ollama/releases` (`ollama-darwin.tgz`, v0.34.4) — это **universal-бинарник** (x86_64 + arm64) с `minos 14.0`, собранный самой командой Ollama для широкой совместимости. У официальной сборки другая структура: не Homebrew-style `lib/ollama/llama-server`, а всё плоско в одной папке — `ollama`, `llama-server`, `llama-quantize`, набор `libggml-cpu-<microarch>.so` (нужны для CPU-инференса на разных Intel-процессорах), `libggml*/libllama*/libmtmd*.dylib` (общие библиотеки для x86_64-среза), и **`mlx_metal_v3/` + `mlx_metal_v4/`** (~185MB и ~208MB) — на Apple Silicon Ollama 0.34.x использует Apple MLX как Metal-бэкенд вместо голого llama.cpp-Metal, и именно в `libmlx.dylib` реально находится символ `MTLResidencySetDescriptor` (двумя версиями — под старые/новые GPU-семейства, выбирается динамически в рантайме под конкретное железо/OS, что и объясняет, почему официальная сборка не падает на 14.5, а наша падала). `resources/ollama_bin/` полностью заменена на эту официальную плоскую раскладку; команда сборки упрощена до одного `--add-data` вместо трёх `--add-binary`. **Побочный эффект:** размер бандла вырос примерно вдвое (см. итоговый размер выше) — цена универсальной совместимости по архитектуре и версии macOS. Статус проверки: пересобрано и протестировано локально (dev-машина, macOS 15.5); повторный тест на машине коллеги (macOS 14.5) — ожидается после того, как новый `.zip` будет отправлен.

### Итоговый список нетронутых системных исправлений (вне `desktop_app/`)
- `~/.pyenv/versions/3.12.0/lib/python3.12/site-packages/` — удалён пакет `pathlib` (1.0.1).
- `~/.pyenv/versions/3.12.0/lib/python3.12/site-packages/scipy/stats/_distn_infrastructure.py` — убрана строка `del obj` (после явного разрешения пользователя).

Оба изменения не влияют на обычную работу этих библиотек вне PyInstaller-заморозки.

---

## 7. Как передать `.app` другому человеку

1. `dist/ProteomicsAssistant.zip` (уже создан, `ditto -c -k --sequesterRsrc --keepParent`).
2. Отправка — любым каналом, выдерживающим ~465MB (Slack ok, email обычно нет).
3. Получателю: распаковать → правый клик на `.app` → «Открыть» → подтвердить один раз (Gatekeeper, т.к. приложение не подписано Apple Developer ID) → дальше обычный двойной клик.
4. Только Apple Silicon (arm64) Mac.
5. Первый запуск скачает `qwen2.5:14b-instruct` (~9GB) через `ollama pull`, если модели ещё нет — нужен интернет.

Для устранения Gatekeeper-предупреждения полностью — нужна нотарификация через Apple Developer ID ($99/год), не делали.

---

## 8. Что дальше (не сделано)

- Windows `.exe`-сборка — отложена по явному решению пользователя ("сначала проверю macOS сам").
- Нотарификация/подпись `.app`.
- Персистентная память диалога между запусками (осознанно отложено на старте).
- `PeptideDataset` — полная memmap-оптимизация (требует отдельного этапа предобработки пептидов в fixed-shape формат), решили не делать — риск/выгода не оправдан.
- `num_workers` в DataLoader — сознательно не трогали, низкий ожидаемый эффект, требует отдельного глобального патча `torch.utils.data.DataLoader`.
