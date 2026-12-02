# Week 9 Jinja CI pilot

## Итог

Итог обеих когорт — `no_eligible_candidates`. Полных пар pytest, raw positives и подтверждённых изменений нет. Доля пар с падением вне изменённой функции — `null` (`0/0`, наблюдений нет). Это результат отбора источника, а не оценка качества модели.

| Когорта | Запуски | Уникальные head SHA | Ранее учтены W7 | Новые лиды | CI-кандидаты | Replay-ready | Confirmed changes |
|---|---:|---:|---:|---:|---:|---:|---:|
| `planning_backfill` | 49 | 48 | 30 | 18 | 2 | 0 | 0 |
| `fresh_ci` | 0 | 0 | 0 | 0 | 0 | 0 | 0 |

Frozen cohort содержит только ранее сохранённые красные запуски. Из двух красных целевых tox-шагов SHA `5932ab02…` исключён как spam, а `c1552d03…` не удалось подтвердить как PR. В fresh cohort за непрерывный период нет новых workflow-запусков и открытых CI runs. Пересечение SHA между когортами — 0; объединение содержит 48 уникальных head SHA.

## Fresh capture

Сохранённый снимок имеет `capture_status=complete`, 3 API-запроса, 0 ошибок, 0 failure runs, 0 main pushes и 0 открытых запусков. Он охватывает два непрерывных UTC-интервала:

- `2026-12-01T20:45:34Z` — `2026-12-02T12:48:04Z`
- `2026-12-02T12:48:04Z` — `2026-12-02T21:06:16Z`

Хэши входов: frozen snapshot `a4d538b2b5c70a1542dde3f0792f4c3cf743e193567694891d5280e2dc0a89d3`; fresh snapshot `ff30839419a8ca7bb8df6617e637b38404c523db6d00f5640dde356caad56887`. Эти значения также записаны в `summary.json` каждой когорты.

## Команды для офлайн-повтора

Команды заново строят inventory и отчёты из сохранённых входов. Replay завершается no-op при пустой очереди, не создаёт venv и не запускает Jinja pytest.

```sh
W9=.cache/week9
SRC=docs/measurements/week9
mkdir -p "$W9/frozen/evidence" "$W9/fresh/evidence"
printf '[]\n' > "$W9/frozen/reviews.json"
printf '[]\n' > "$W9/fresh/reviews.json"

python3.13 scripts/week9_ci.py inventory \
  --snapshot "$SRC/jinja-ci-planning-snapshot.json" \
  --out "$W9/frozen/inventory.json"
python3.13 scripts/week9_ci.py replay \
  --inventory "$W9/frozen/inventory.json" --repo "$W9/jinja" \
  --out-dir "$W9/frozen/evidence" --python "$(command -v python3.13)"
python3.13 scripts/week9_ci.py report \
  --inventory "$W9/frozen/inventory.json" \
  --evidence "$W9/frozen/evidence" --reviews "$W9/frozen/reviews.json" \
  --out-dir "$W9/frozen"

python3.13 scripts/week9_ci.py inventory \
  --snapshot docs/measurements/week9/pilot/fresh/snapshot.json \
  --out "$W9/fresh/inventory.json"
python3.13 scripts/week9_ci.py replay \
  --inventory "$W9/fresh/inventory.json" --repo "$W9/jinja" \
  --out-dir "$W9/fresh/evidence" --python "$(command -v python3.13)"
python3.13 scripts/week9_ci.py report \
  --inventory "$W9/fresh/inventory.json" \
  --evidence "$W9/fresh/evidence" --reviews "$W9/fresh/reviews.json" \
  --out-dir "$W9/fresh"
```

Последние команды вывели следующие ключевые счётчики:

```text
frozen inventory: input_runs=49, heads=48, new_heads=18, replay_ready=0
frozen replay: status=no_ready_pairs, selected=0, started=0
frozen report: status=no_eligible_candidates, confirmed_unique_changes=0, outside=0/0
fresh inventory: input_runs=0, heads=0, replay_ready=0
fresh replay: status=no_ready_pairs, selected=0, started=0
fresh report: status=no_eligible_candidates, confirmed_unique_changes=0, outside=0/0
```

## Сохранённые файлы и контрольные суммы

- `frozen/` — inventory, summary, Markdown report, пустые решения ревьюера и no-ready replay summary.
- `fresh/` — те же файлы плюс компактный self-contained CI snapshot с границами обоих интервалов.
- Положительных пар нет, поэтому JUnit/log bundle не создан.

SHA256 отслеживаемых основных артефактов:

| Файл | SHA256 |
|---|---|
| `frozen/inventory.json` | `26a81e111df1051f61e07523f1a919253b2b3eb82b9e412ade4dfed070b0ab58` |
| `frozen/summary.json` | `e40d143323a5f8c764ef3c073310c693cf59263c8f133cc98d64a64473248444` |
| `frozen/report.md` | `041eeb5efee98fa3e561035b33dc849304d378abeede4c37d29649751daddae8` |
| `fresh/snapshot.json` | `ff30839419a8ca7bb8df6617e637b38404c523db6d00f5640dde356caad56887` |
| `fresh/inventory.json` | `059b2cc23dab7daff81e84736481b14a2cb6b748aa899786e6fdd818e8dc8aa7` |
| `fresh/summary.json` | `8b04e86b0f006b5c57f97c94d56387a12c8fe266be146fbf2d1e8193789b47b3` |
| `fresh/report.md` | `8950369c9fa8766e6915eeafcc379d9dcd545bb06d55839803eb1a4540e80df0` |

## Проверки и ограничения

- Week 9 + feasibility/resume tests: 86 passed за 1.93 секунды. Ruff E4/E7/E9/F по `scripts/`, format check и `git diff --check` прошли.
- Полный `scripts/mutate`: 355 passed за 129.71 секунды. Первый локальный запуск без Rust CLI не является итоговой проверкой; CLI собран в отдельный ignored каталог `.cache/week9-cargo-target`, после чего финальный полный прогон прошёл.
- Replay к Jinja не выполнялся: после provenance-фильтрации и в свежем окне не осталось кандидатов. Docker daemon недоступен; внешний pytest без Linux worker и eligible SHA не запускался.
- Workflow snapshots описывают только выбранные CI события. Они не дают знаменатель всех PR/коммитов и не являются несмещённой оценкой частоты регрессий.
- Сравнение ранкеров пропущено: этот пилот не сформировал новых подтверждённых positives.
