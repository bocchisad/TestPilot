# Week 10 · Проверка источника реальных CI-падений

**GitHub-снимок:** 2026-12-03 07:38:32 UTC; **повторная проверка PR и CI log:** 2026-12-03 10:00 UTC; **локальный preflight:** 2026-12-03 17:00 UTC. Это инвентаризация GitHub-метаданных, статический разбор CI log и setup-only проверка runner. Четыре pytest-прогона не запускались. Полная сводка и строки по head/run/job лежат в [source-feasibility.json](source-feasibility.json).

## Jinja

Jinja остаётся `data_insufficient`: в [инвентаре Week 8](../week8/data-inventory.md) — **1 подтверждённый real positive из требуемых 10**, не хватает 9.

- Сохранённый CI-снимок Week 9 содержит 49 workflow runs и 48 уникальных head SHA. В нём были только workflow runs с общим `conclusion=failure`.
- При read-only проверке всех matrix jobs у этих 49 запусков обнаружено 13 уникальных SHA с упавшим tox test-step. Девять SHA уже есть в списке Week 7, четыре новые:
  - `5932ab02…` — точный head PR [#2196](https://github.com/pallets/jinja/pull/2196), помечен AI spam;
  - `1a563d1d…` — точный head PR [#2184](https://github.com/pallets/jinja/pull/2184), AI spam;
  - `a15b318b…` — точный head PR [#2183](https://github.com/pallets/jinja/pull/2183), AI spam;
  - `c1552d03…` — только совпадение по имени fork-ветки с PR #2255; SHA не является его head и не входит в список его commits. Происхождение не подтверждено.
- Итого по сохранённой матрице: **0 новых replay-ready пар**. Linux CPython 3.13 фильтр Week 9 также давал 0 готовых пар. Результаты старой истории не пересчитываются и не добавляются повторно.
- Повторная проверка свежего окна `2026-12-02T21:06:16Z..2026-12-03T07:38:32Z` вернула 0 PR workflow runs.

## Запасные источники

Скрининг всех PR runs workflow Tests за фиксированное окно `2026-09-04T00:00:00Z..2026-12-03T07:38:32Z`. Общий `conclusion=failure` здесь только грубый фильтр, это не число падений тестов и не positives.

| Repo / workflow | Runs / unique heads | Success / failure / cancelled | Что показал разбор красных jobs |
|---|---:|---:|---|
| `pytest-dev/pluggy`, Tests `40560114` | 263 / 261 | 254 / 9 / 0 | Один проверенный PR-кандидат: #818, два упавших PyPy test jobs на одном SHA. Пять benchmark jobs не относятся к обычному suite; остальные красные runs не дали test-job кандидата. |
| `pallets/werkzeug`, Tests `1319837` | 82 / 82 | 63 / 7 / 12 | Есть tox failures, но exact PR membership для подходящих head не подтверждён. Пока не готово к replay. |
| `pallets/flask`, Tests `1367898` | 6 / 6 | 2 / 4 / 0 | Малый объём; один точный PR #6168 уже смержен, остальные лиды не прошли проверку происхождения в этом скрининге. |
| `pallets/itsdangerous`, Tests `1278724` | 5 / 5 | 3 / 2 / 0 | Оба падения были в typing job, не в test suite. |

Workflow исходники: [Pluggy](https://github.com/pytest-dev/pluggy/blob/main/.github/workflows/test.yml), [Werkzeug](https://github.com/pallets/werkzeug/blob/main/.github/workflows/tests.yaml), [Flask](https://github.com/pallets/flask/blob/main/.github/workflows/tests.yaml), [ItsDangerous](https://github.com/pallets/itsdangerous/blob/main/.github/workflows/tests.yaml).

## Единственный pilot lead: Pluggy PR #818

- PR [#818](https://github.com/pytest-dev/pluggy/pull/818) всё ещё `open`, его base/head — закреплённые `3fc9e561ea7e72a95549673d79ebdaf4a9fae829` / `73d51663b7d560079492f4e0cf0cd86a141ad061`.
- Workflow run `41406047681` завершил с ошибкой jobs `test (ubuntu-pypy3)` и `test (windows-pypy3)`. Это две среды одной пары, а не две независимые PR-группы. Зафиксированные job-времена — 57 и 61 секунд. Ubuntu job log показывает PyPy 3.10.16, pip 26.2.2, setuptools 84.2.1, tox 4.65.0 и coverage 7.16.2.
- Ubuntu PyPy log содержит `20 failed, 230 passed, 1 skipped`; 20 failed IDs распределены по 8 функциям. Проверка деревьев base/head показывает: **8/8 функций отсутствуют в base и добавлены в head**, все 20 failures — новые тесты. Shared failing IDs в этом единственном CI run: **0**. Следовательно, workflow красный из-за новых тестов и пока не подтверждает shared-test сигнал. Это статическая классификация CI evidence, не четырёхпрогонный label.
- PR меняет исходники и два файла тестов (`testing/test_helpers.py`, `testing/test_pluginmanager.py`). Новые тесты не являются positives; считаются только общие тесты base/head, падающие дважды на head и проходящие дважды на base. `test_modified_in_head` и результат без изменённых тестовых функций показываются отдельно.
- Это один проверенный pilot lead, **не подтверждённый positive**. Он не закрывает недостающие 9 Jinja примеров и не даёт права объединять Pluggy с Jinja.
- В [успешном CI base run](https://github.com/pytest-dev/pluggy/actions/runs/40457086342) tox summary: `25.36s = setup 10.77s + cmd 14.60s`; в [head run](https://github.com/pytest-dev/pluggy/actions/runs/41406047681) — `27.35s = setup 10.89s + cmd 16.46s`. Для локального runner отдельно измерена подготовка обоих деревьев — **47.556s**. Оценка четырёх запусков после подготовки: `47.556 + 2×14.60 + 2×16.46 = 109.676s` (около **1:50**). Это оценка по одному CI наблюдению на base/head; не p90 и не гарантия, особенно под amd64-эмуляцией. Жёсткий лимит runner — **300s на пару**.

## Локальная подготовка и dry run

- Запущен локальный Docker Desktop `29.6.2`; сервер на Apple Silicon `linux/aarch64`. Для совпадения с CI создан pinned image на Ubuntu 26.04 (`resolute`) с amd64 эмуляцией и PyPy 3.10.16 / PyPy 7.3.19. В image добавлен `libsqlite3-0` **3.46.1-9ubuntu0.5**: без него `coverage 7.16.2` не запускался (`libsqlite3.so.0` отсутствовал). После добавления `coverage --version` проходит, а `ldd` находит SQLite.
- Изолированный runtime image: `testpilot-week10-ubuntu-pypy:local`, image digest `sha256:5af692b6b5206da1a4a5fd4ede96ea1cabe723b22f051d30d34a0743f0dd0b19`. Сохраненная [рецептура Docker](runner-preflight/Dockerfile), SHA256 `2ab5370d6e2f3096cfa005def0382420025bc7bfcb0d54b8609859926d91e1ff`; runner SHA256 `dd5a50038feab6f3dabb78e4afcb84e044f490f5d4fd70805de311d5a57e067a`.
- Runner static preflight завершился `preflight_ready` за 0.582s; PyPy версия и `unshare --net` доступны. Затем `--prepare-only` завершился `prepared_no_tests` за **47.556s**: два временных worktree, pinned wheels для base/head и tox env `pypy3-coverage` созданы успешно. `pytest_started=false`; манифест включает логи и wheel SHA256. Подготовка использовала предварительно прогретый pip cache.
- Артефакты: [static preflight](runner-static-preflight/) и [setup-only прогон](runner-preflight/). В `pair.json` записаны SHA256 и Git blob SHA1 runner и observer-плагина. Runner unit tests: `python3.14 -m pytest -q tests/test_week10_pair_replay.py` — **18 passed**; `ruff check` и `ruff format --check` для runner/tests прошли.
- Команда setup-only внутри контейнера: `python /runner/week10_pair_replay.py --repo /repo --python /opt/pypy-env/bin/python --out /out --prepare-only`; весь каталог `scripts/` смонтирован в `/runner`, чтобы `week9_pytest_observer.py` был доступен и его hash попадал в manifest. Для четырёх тестовых прогонов нужен `--run-tests`; он здесь не передавался. Во время самих тестов runner использует `unshare --net`.
- Пара PR #818 остаётся отдельным следующим шагом, требующим явного согласия владельца. По оценке выше она укладывается в лимит 300s, но отдельный запуск pytest не выполнялся и результат пары неизвестен.

## Ограничение среды

Хостовый `pypy3` отсутствует; вместо него используется отдельный Ubuntu amd64 контейнер, а системный Python не менялся. На закреплённом workflow PyPy задаётся как `pypy3.10`, tox env — `pypy3-coverage`; CI обновляет `pip setuptools`, ставит `tox coverage`, задаёт `TOX_ENV=pypy3-coverage` и вызывает `tox run --installpkg dist/*.whl`. Предыдущая черновая запись `uv run ...` была неточной. Контейнерная подготовка требует сети для OS/pip пакетов; непосредственно тестовая команда изолируется через `unshare --net`. Случай отсутствующей системной библиотеки исправлен и задокументирован; при ошибке setup будущая пара должна завершиться как `env_incompatible`, не negative label.
