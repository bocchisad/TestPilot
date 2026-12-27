# Pluggy #818 · 2026-12-27

**no_shared_existing_test_signal**. В [PR #818](https://github.com/pytest-dev/pluggy/pull/818) все 226 общих тестов прошли четыре раза. Из 25 новых случаев 20 стабильно падали, 4 прошли, 1 пропущен. Для оценки отбора существующих тестов получено 0 положительных изменений из 1 пары. По этой паре нельзя оценивать качество ранжирования. Jinja остаётся отдельной когортой с результатом data_insufficient.

| Запуск | Всего | Прошли | Упали | Пропуск | Код tox | Время, с |
|---|---:|---:|---:|---:|---:|---:|
| base-1 | 226 | 226 | 0 | 0 | 0 | 14.590 |
| base-2 | 226 | 226 | 0 | 0 | 0 | 11.306 |
| head-1 | 251 | 230 | 20 | 1 | 1 | 15.265 |
| head-2 | 251 | 230 | 20 | 1 | 1 | 12.010 |

Источник таблицы — четыре XML и соответствующие JSON в `pilot-818-offline/` внутри [архива](pluggy-818-evidence.zip). По `pair.json` все запуски полные, статус completed. Время пары 86.563 с из 300 с, включая 33.181 с подготовки. Предварительная оценка 109.676 с приведена в [плане](../../plans/2026-12-03-testpilot-week10-plan.md). Первая попытка отдельно остановилась на установке pip 26.2.2 через 18.477 с до старта pytest (`pilot-818/runtime-install.log`, `pilot-818/pair.json`). Для повторной попытки использованы локальные пакеты из кеша подготовки. Сеть отключена для всего контейнера.

## Проверка исходных данных

Перед запуском `gh pr view 818 -R pytest-dev/pluggy --json state,headRefOid,baseRefOid` вернул OPEN, base `3fc9e561ea7e72a95549673d79ebdaf4a9fae829`, head `73d51663b7d560079492f4e0cf0cd86a141ad061`. В [diff](https://github.com/pytest-dev/pluggy/compare/3fc9e561ea7e72a95549673d79ebdaf4a9fae829...73d51663b7d560079492f4e0cf0cd86a141ad061) изменены два модуля пакета, два тестовых файла и changelog.

Независимый пересчёт по classname и name из JUnit и сравнение функций через AST записаны в `recount.txt`. Повторы совпали по всем ID и исходам. В testing/test_helpers.py упали 7 новых случаев, в testing/test_pluginmanager.py — 13. Все они относятся к добавленным функциям. Падения только в новых функциях наблюдались в 1 из 1 пары, только в изменённых существующих — в 0 из 1. В неизменённых функциях 0 падений. Для общих positives `test_modified_in_head=null` и `test_modified_by_id={}`, поскольку таких ID нет.

## Воспроизведение

Использованы [образ и PyPy из подготовки](source-feasibility.md), полный клон Pluggy с refs/pr/818 и локальные wheels из `wheelhouse.sha256`. Команда из корня TestPilot для пустого каталога вывода

```bash
docker run --rm --platform linux/amd64 --cap-add SYS_ADMIN -v "$PWD/scripts:/runner:ro" -v "$PWD/.cache/week10/pluggy-full-818:/repo" --network none -v "$PWD/.cache/week10/wheelhouse:/wheels:ro" -e PIP_NO_INDEX=1 -e PIP_FIND_LINKS=/wheels -v "$PWD/.cache/week10/pilot-818-offline:/out" -e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0=/repo testpilot-week10-ubuntu-pypy:local /opt/pypy-env/bin/python /runner/week10_pair_replay.py --repo /repo --python /opt/pypy-env/bin/python --out /out --timeout 300 --run-tests >.cache/week10/pilot-818-offline.stdout.json
```

После распаковки архива в текущий каталог пересчёт выполняется командой `python3 recount.py pilot-818-offline .cache/week10/pluggy-full-818`. Манифесты содержат SHA256 файлов, pair.json содержит версии и хеши скриптов. SHA256 архива `0a7d52dae95b05e02287d69449cf4587f373746cf2dbae99245ea722e8f9de70`.

По правилу остановки выборку не расширяли. Windows не входила в пилот. Обучение и сравнение модели с cov_lines не проводились.
