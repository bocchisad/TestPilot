# TestPilot Week 10 · План для Luna

> Исполнять после принятия [SPEC](../specs/2026-12-03-testpilot-week10-spec.md). Ветка `feat/week10` от `origin/main` `f7ed3fe31769508d9a6c7567491e27b17758fc34`. Чекбоксы закрывать только по фактическому результату. Плановые часы — инженерная оценка, не замер.

## Задача и границы

Проверить один зафиксированный реальный CI-кандидат в `pytest-dev/pluggy` PR #818 на наличие стабильных падений shared tests. Jinja новых подходящих кандидатов в зафиксированном наборе не имеет; Jinja остаётся `data_insufficient` и не смешивается с Pluggy. Изменения TestPilot ограничены отдельным измерительным runner/evidence; продуктовый ранкер, данные Week 7–9, сайт и `main` не менять.

**Оценка разработки:** 4–7 часов на runner, тесты и отчёт.
**Dry-run estimate одного pair:** локальная подготовка base/head с прогретым pip cache — 47.556s; observed test phase из CI — base 14.60s ×2, head 16.46s ×2. Итого `47.556 + 2×14.60 + 2×16.46 = 109.676s` (около 1:50). Это одна CI-наблюдаемая длительность на base/head, не p90 и не гарантия; amd64 под эмуляцией может быть медленнее. Week 9 cap 300s охватывает worktree setup, окружения, четыре suite запуска и аудит evidence (кроме финальной уборки). При достижении 300s pair остановить. Четырёхпрогонный pair запускается только после отдельного согласия владельца.

## Task 0 · Закрепить входы и среду — 30–60 минут

- [x] Сверить `origin/main` после PR #12 и создать локальную `feat/week10` от `f7ed3fe`.
- [x] Сохранить CI source inventory в `docs/measurements/week10/source-feasibility.json` и объяснение в `source-feasibility.md`.
- [x] После принятия плана повторно проверить, что PR #818 всё ещё открыт и его head — `73d51663b7d560079492f4e0cf0cd86a141ad061`. На 2026-12-03 PR открыт, base/head совпадают с закреплёнными SHA; новый head не подставляется.
- [x] Проверить `.github/workflows/test.yml` именно на base SHA: `actions/setup-python` задаёт `pypy3.10`; setup шагает `python -m pip install --upgrade pip setuptools`, затем `python -m pip install tox coverage`; Linux job вызывает `TOX_ENV=pypy3-coverage tox run --installpkg dist/*.whl`. Предыдущая запись про `uv run` была неточной и исправлена. `tox.ini` задаёт `testing` dependencies и `coverage run -m pytest`. Поиск сетевых вызовов в тестах — статическая проверка, без запуска.
- [x] Поднять изолированный PyPy 3.10.16 runtime в Docker Ubuntu 26.04 amd64 под эмуляцией, не устанавливая PyPy в системный Python. Установить pinned tox/coverage и подготовить base/head wheels + tox env через `--prepare-only`. При первом smoke-check обнаружен и исправлен отсутствующий `libsqlite3.so.0`; recipe и setup artifacts сохранены в `docs/measurements/week10/runner-preflight/`.
- [x] Составить dry-run estimate: подготовка 47.556s с warm pip cache; четыре test phases оцениваются в 2×14.60s base + 2×16.46s head по CI tox summaries. Полная оценка — 109.676s (~1:50), жёсткий cap 300s. Сырые CI durations и предпосылки записаны в `source-feasibility.md/json`; это не p90. Статический runner preflight: 0.582s, `pytest_started=false`; setup-only runner: 47.556s, `pytest_started=false`.

**Приёмка:** base/head SHA, PR provenance, workflow/environment, runtime availability и смета записаны до тестового запуска. Ни один label ещё не создан.

## Task 1 · Runner и воспроизводимые evidence — 2–4 часа

- [x] Добавить измерительный runner в `scripts/week10_pair_replay.py`: pinned repo/base/head validation, exact PyPy runtime check, pinned base/head wheels, tox `pypy3-coverage`, четыре последовательных режима и evidence manifest. Тесты запускаются только через отдельный `--run-tests`; артефакты содержат JUnit, stdout/stderr, exit code, collection/outcomes, external source SHAs, Git blob SHA1 и SHA256 runner + observer.
- [x] Во время тестовой команды требовать Linux network namespace (`unshare --net`); preflight проверил доступность namespace. В тестовую команду передаётся `--skip-env-install`, поэтому во время pytest не ставятся зависимости. Setup-only режим зафиксирован отдельно и не выполняет тесты.
- [x] Запускать runner с полным каталогом `scripts/` на `PYTHONPATH`: `week9_pytest_observer.py` необходим для collection/outcome evidence; runner проверяет его наличие до подготовки и записывает его Git blob SHA1 + SHA256.
- [x] Использовать одинаковый tox env `pypy3-coverage` и версии Python/tox/coverage на base/head; собранные wheels соответствуют закреплённым SHA. Деревья и их изменённые пути заносятся в JSON.
- [x] Применить нормализацию JUnit ID и независимый collection observer; неполный XML/коллекция/deselection/расхождение invalidates evidence.
- [x] Добавить unit-тесты shared ID, стабильных/failure outcomes, flaky/missing IDs, collection errors, duplicates, incomplete four-run set, checksum manifest, provenance runner/observer и сохранение логов при timeout. Проверка: `python3.14 -m pytest -q tests/test_week10_pair_replay.py` — 18 passed; `ruff check` и `ruff format --check` для runner/tests прошли.

**Приёмка:** runner не может выдать positive без четырёх полных прогонов и проверки исходных XML/observer; manifest даёт повторную проверку файлов. На этапе подготовки реальная пара ещё не запускалась.

## Task 2 · Pilot PR #818 — один pair, до 5 минут

- [x] В отдельном checkout получены base `3fc9e561ea7e72a95549673d79ebdaf4a9fae829` и head `73d51663b7d560079492f4e0cf0cd86a141ad061`.
  2026-12-26 при подготовке пилота PR #818 открыт. Оба checkout чистые, пять путей diff совпали с `runner-preflight/pair.json`. Полная копия в `.cache/week10/pluggy-full-818` заменяет частичный клон для пилота. Проверены размеры и SHA256 всех 10 файлов из двух манифестов, digest локального Ubuntu PyPy совпал с сохранённым. Прогоны завершены 2026-12-27. См. [результат пилота](../measurements/week10/pluggy-818.md).
- [x] Запустить Ubuntu PyPy CI-equivalent env (`pypy3-coverage`): base ×2, head ×2. Windows job в этот пилот не включать. Проверить локальную фактическую длительность; остановиться на 300s для pair или при ошибке установки/сборки.
- [x] После завершения независимо пересчитать stable shared-test positives из четырёх JUnit. Сопоставить IDs с изменёнными/новыми функциями в `testing/test_helpers.py` и `testing/test_pluginmanager.py`; новые тесты не считать.
- [x] Показать `test_modified_in_head`, число shared стабильных failures, количество пар с падениями только в изменённых тестовых функциях, и результат по неизменённым тестовым функциям.
- [x] Сохранить report с командой, stdout summary, путями, hashes, временем и любыми исключениями.

**Приёмка:** ровно один уникальный PR/test-set максимум. Один и тот же PR не удваивается из-за Linux и Windows CI. Неполные/нестабильные результаты — unknown/excluded.

## Task 3 · Независимый разбор и остановка — 1–2 часа

- [x] Сопоставить report с GitHub PR/commit metadata и исходными JUnit; проверить, что source/test classification не опирается на текст отчёта самого runner.
- [x] Если positives = 0: зафиксировать `no_shared_existing_test_signal`; не расширять выборку автоматически.
- Не применимо при нуле positives. Если positives ≥1: добавить их только в отдельную Pluggy-когорту и запросить отдельное решение о расширенном source inventory. Не выдавать model-vs-`cov_lines` метрики и не закрывать Jinja shortfall.
- [x] В отчёте назвать незавершённое и причину, включая отсутствие PyPy/runtime или недоступность PR/объектов.
- [x] Подготовить отдельные commit(s) в `feat/week10` и diff для ревью. Не push/merge без явной просьбы.

**Финальная приёмка недели:** источник, replay command и четыре прогона проверяемы; labels следуют предрегистрации; рецензент может воспроизвести итог. Успешный пилот означает только «источник дал/не дал сигнал на одной PR-паре», не оценку качества модели.
