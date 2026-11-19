"""Publish compact metrics/history and a readable report from a completed local run."""
import argparse
import hashlib
import json
from pathlib import Path


NAMES={'title':'Название','authors':'Авторы','abstract':'Аннотация','keywords':'Ключевые слова',
       'journal':'Журнал','publication_year':'Год','doi':'DOI','udc':'УДК',
       'publication_date':'Дата публикации','received_date':'Дата поступления','accepted_date':'Дата принятия'}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--run',type=Path,required=True)
    parser.add_argument('--summary',type=Path,required=True)
    parser.add_argument('--markdown',type=Path,required=True)
    args=parser.parse_args()
    report=json.loads((args.run/'report.json').read_text(encoding='utf-8'))
    history=json.loads((args.run/'history.json').read_text(encoding='utf-8'))
    subdir=report.get('checkpoint_subdir','best')
    weights=args.run/subdir/'model.safetensors'
    with weights.open('rb') as stream: sha=hashlib.file_digest(stream,'sha256').hexdigest()
    summary={**report,'history':history,'checkpoint':str(weights.resolve()),
             'checkpoint_bytes':weights.stat().st_size,'checkpoint_sha256':sha}
    args.summary.parent.mkdir(parents=True,exist_ok=True)
    args.summary.write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    base=report['baseline']['test'];fine=report['finetuned']['test']
    pct=lambda value:f'{100*value:.1f}'
    fixed=report.get('selection_strategy')=='last_epoch_no_selection'
    selected_epoch=report.get('selected_epoch',report.get('best_epoch'))
    training_description=(f'Задано {report["epochs_requested"]} эпох; выполнено {report["epochs_completed"]}. '
                          f'Сохранена последняя эпоха **{selected_epoch}**. '
                          f'Постоянный lr={report["learning_rate"]}, без warmup, scheduler и early stopping. '
                          'Валидация и подбор порогов выполнены только после завершения обучения.' if fixed else
                          f'Выполнено {report["epochs_completed"]} эпох; выбрана эпоха **{selected_epoch}** по macro F1 на validation.')
    lines=['# Дообучение извлечения метаданных — 12 ноября 2026', '',
           'Выполнено локальное обучение и сравнение с исходной GLiNER на 15 отложенных статьях. Рабочее приложение не изменено; квантование не выполнялось.', '',
           '## Что именно обучено', '',
           f'Из `urchade/gliner_multi-v2.1` перенесены 208 совместимых тензоров: 279 502 080 параметров. Span-выход с шириной 12 заменён token-level scorer для длинных названий и аннотаций. Новая модель содержит **{report["parameters"]:,} параметров**, обучалось **{report["trainable_parameters"]:,}**: последние четыре слоя энкодера и выходные слои. Это адаптация архитектуры и обучение, а не дообучение неизменённой span-модели.', '',
           f'{report["training_articles"]} обучающих статей, {report["validation_articles"]} validation и {fine["documents"]} test, с разными журналами между частями. {report["training_windows"]} обучающих окон. {training_description} Пороги каждого поля выбраны только на validation; test не участвовал в обучении и выборе.', '',
           '## Итог на test', '',
           f'Средний F1 по представленным полям: **{pct(base["macro_f1_supported_fields"])} → {pct(fine["macro_f1_supported_fields"])}**. Micro F1: **{pct(base["micro"]["f1"])} → {pct(fine["micro"]["f1"])}**.', '',
           '**Это F1 принадлежности слов полю с весами по длине, не процент полностью правильно заполненных карточек.** Слова сопоставляются с исходными символьными spans; micro сильнее зависит от длинных аннотаций. Последний столбец требует полного совпадения всех помеченных слов поля в документе, включая повторные размеченные упоминания. Он строже, чем нахождение хотя бы одного правильного значения.', '',
           '| Поле | Статей с текстовой разметкой | F1 до | F1 после | Precision после | Recall после | Полное совпадение маски после |',
           '|---|---:|---:|---:|---:|---:|---:|']
    for field,name in NAMES.items():
        b=base['fields'][field];v=fine['fields'][field]
        if v['documents_with_gold']:
            lines.append(f'| {name} | {v["documents_with_gold"]} | {pct(b["f1"])} | {pct(v["f1"])} | {pct(v["precision"])} | {pct(v["recall"])} | {v["exact_word_mask_documents"]}/{v["documents_with_gold"]} |')
        else:
            lines.append(f'| {name} | 0 | — | — | {pct(v["precision"])} | — | — |')
    lines+=['', 'Поля без текстовой разметки не включены в macro F1. Название журнала и год только из CSV не считаются ответом модели. Пропущенные/лишние слова учитываются; никакие ответы не исправлялись шаблонами или CSV после предсказания.', '',
            '## История обучения' if fixed else '## История validation', '',
            '| Эпоха | Train loss | LR |' if fixed else '| Эпоха | Train loss | Macro F1 | Micro F1 |',
            '|---|---:|---:|' if fixed else '|---|---:|---:|---:|']
    for item in history:
        if fixed:
            lines.append(f'| {item["epoch"]} | {item["training_loss"]:.4f} | {item["learning_rate"]} |')
        else:
            val=item['validation']
            lines.append(f'| {item["epoch"]} | {item["training_loss"]:.4f} | {pct(val["macro_f1_supported_fields"])} | {pct(val["micro"]["f1"])} |')
    peak=max(item['cuda_peak_allocated_bytes'] for item in history)
    lines+=['', '## Ресурсы и файлы', '',
            f'- Устройство: {report["hardware"]}; batch 2, FP16 autocast, четыре CPU-потока.',
            f'- Эпохи обучения{" вместе с validation" if not fixed else ""}: {sum(e["epoch_seconds"] for e in history):.1f} с. Пик аллокатора PyTorch: {peak/2**30:.2f} ГиБ; это не вся занятая память видеокарты.',
            f'- Итоговый проход token-модели по 15 тестовым статьям: {report["finetuned"]["test_seconds"]:.1f} с. Baseline: {report["baseline"]["test_seconds"]:.1f} с. Декодеры/батчирование различаются; это не строгий бенчмарк скорости.',
            f'- Веса FP32: {weights.stat().st_size:,} байт; `{weights.resolve()}`.',
            f'- SHA-256: `{sha}`.',
            f'- Пороги и схема: `{subdir}/article_extraction.json`; конфигурация/токенизатор сохранены рядом с весами.',
            '- Полные результаты по 15 статьям: `test_predictions.json`, `baseline_test_predictions.json` в каталоге запуска. В них сохранены исходные spans и необработанные предсказания.',
            '- Компактный JSON с конфигурацией, историей, метриками и контрольной суммой: `processor/experiments/results/article-finetune-summary.json`.', '',
            '## Как повторить и применить локально', '',
            'Команды обучения и проверки отдельного TXT приведены в `processor/experiments/README.md`. Используйте `predict_article_metadata.py`, поскольку здесь собственное inside-декодирование длинных полей. Стандартный `predict_entities` сохранённого checkpoint может дать другие ответы.', '',
            '## Ограничения', '',
            'Это один запуск с одним seed на предварительной разметке ассистента. В test всего 15 статей; редкие даты представлены недостаточно для устойчивого вывода. Нужна независимая человеческая проверка разметки и дополнительные документы.', '',
            'Сотня выбрана по наличию явных обозначений аннотации и ключевых слов. Это смещение к более простым текстам. Результат не подтверждает универсальность для статей без этих обозначений, дипломов и конкурсных положений. Оригинальных PDF/координат страниц нет, поэтому устойчивость к колонкам и OCR здесь не измерена.', '',
            'Сравниваются исходная span-GLiNER и обученная token-GLiNER с другим декодером. Улучшение нельзя приписать только обновлению весов. Рассматриваются первые 16 000 символов с фиксированными окнами; по полным документам за этим пределом выводов нет. Веса не подключены к рабочему processor автоматически.', '']
    args.markdown.write_text('\n'.join(lines),encoding='utf-8')
    print(json.dumps({'macro_before':base['macro_f1_supported_fields'],'macro_after':fine['macro_f1_supported_fields'],
                      'checkpoint_sha256':sha},ensure_ascii=False))


if __name__=='__main__':main()
