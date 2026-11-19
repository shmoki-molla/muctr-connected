# Локальное окружение, обучение и INT8
## Окружение Windows

Нужен установленный PyTorch с CUDA, совместимый с видеокартой. Локально использовались Python 3.14, PyTorch 2.11.0+cu128, GLiNER 0.2.30 и Transformers 4.57.6. requirements-gliner.txt фиксирует зависимости, но не выбирает CUDA-сборку PyTorch автоматически.

```powershell
python -m venv --system-site-packages processor/experiments/.venv
processor/experiments/.venv/Scripts/python.exe -m pip install -r processor/experiments/requirements-gliner.txt
processor/experiments/.venv/Scripts/python.exe -m pip install -r processor/experiments/requirements-int8.txt
```

Базовые веса GLiNER/mDeBERTa и токенизатор должны быть доступны загрузчику скрипта. После клонирования Git не восстанавливает их, INT8 checkpoint и локальный кэш автоматически. Не запускайте обучение для обычного старта сайта: восстановите готовый checkpoint из своей локальной копии.

## Датасет

Поместите подготовленный набор в `datasets/article_extraction_500/` (либо article_extraction_100). Нужен полный набор с manifest, разметкой, разбиением и текстами, а не только PDF. Инструменты подготовки находятся в `processor/dataset_tools/`. Разметку и распределение train/validation/test следует проверять вручную; нельзя оценивать обучение на тех же статьях, на которых оно обучалось.

## Обучение

Из корня проекта, выбрав новую папку результата:

```powershell
processor/experiments/.venv/Scripts/python.exe -u processor/experiments/finetune_articles.py --dataset datasets/article_extraction_500 --epochs 10 --lr 0.0001 --batch-size 16 --output processor/experiments/.venv/article-run-new
```

Обучается token-level GLiNER с start/end/inside-выходами. Скрипт проходит заданное число эпох, без ранней остановки; затем подбирает пороги по validation и считает test. Все параметры задавайте явно: значения по умолчанию в скрипте — 100 эпох, lr=0.001 и batch=16. Уже занятую папку результата использовать нельзя.

Сохраняются final/, history.json, run_config.json, validation.json, report.json и предсказания. Метрика F1 по словам поля не равна проценту полностью правильных карточек. Предварительная разметка и редкие даты ограничивают достоверность оценки.

## INT8

Полный FP32 checkpoint нужен для преобразования; повторное обучение не требуется:

```powershell
processor/experiments/.venv/Scripts/python.exe processor/experiments/gliner_int8.py convert --source processor/experiments/.venv/article-run-new/final --output processor/experiments/.venv/article-int8-new --scope all --verify-text путь_к_тексту.txt
```

INT8 хранит линейные веса в сжатом виде и деквантизует их для вычислений. Квантование не исправляет смысловые ошибки извлечения. Скрипт запуска сайта ожидает полный проверенный комплект в `.venv/article-int8-v2/`; размещение одного model_int8.pt без конфигураций/токенизатора недостаточно. Используйте копию готового комплекта или согласуйте путь в Start-PublicationModel.ps1.

