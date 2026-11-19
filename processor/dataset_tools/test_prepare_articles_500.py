"""Regression checks for the semantic footer bug and conservative boundary rules."""
from pathlib import Path
import tempfile
import unittest

from prepare_articles_500 import KEY,annotate,keyword_span,safe_authors
from select_articles import canonical


class AnnotationChecks(unittest.TestCase):
    def test_author_does_not_cross_copyright(self):
        text='ии \n\n© 2022 \n1\n\nРастегаева\n\nРастегаева И.И.'
        found=safe_authors(text,'Растегаева И.И.')
        self.assertEqual([s['text'] for s in found],['Растегаева И.И.'])

    def test_full_names_preserve_literal_text(self):
        text='Иванов Иван Иванович; Петров Пётр'
        self.assertEqual(safe_authors(text,'Иванов И.И.')[0]['text'],'Иванов Иван Иванович')
        self.assertEqual(safe_authors(text,'Петров П.П.')[0]['text'],'Петров Пётр')

    def test_keywords_reject_mixed_citation(self):
        for tail in ['наука, техника. DOI: 10.1234/example','результаты исследования, параметры системы, Установлено влияние параметров.']:
            text='Ключевые слова: '+tail+'\n\nВведение\nТекст'
            self.assertIsNone(keyword_span(text,KEY.search(text),[]))
        text='Ключевые слова: модели, анализ, управление.\n\nВведение\nТекст'
        self.assertEqual(keyword_span(text,KEY.search(text),[])['text'],'модели, анализ, управление.')

    def test_unmarked_abstract_is_provisional(self):
        workspace=Path(__file__).resolve().parents[2]
        temp_root=workspace/'datasets/.article500_work';temp_root.mkdir(exist_ok=True,parents=True)
        with tempfile.TemporaryDirectory(dir=temp_root) as directory:
            root=Path(directory).resolve();self.assertTrue(root.is_relative_to(workspace))
            category=root/'category';category.mkdir();path=category/'elibrary_123_456.txt'
            title='Проверка метода анализа научных документов'
            abstract='В статье рассматривается метод анализа научных документов. Представлены результаты исследования и приведены основные показатели качества автоматического выделения библиографических сведений.'
            path.write_text(title+'\nИванов И.И.\n\nУниверситет\n\n'+abstract+'\n\nКлючевые слова: документы, анализ, сведения.\n\nВведение\nТекст',encoding='utf-8')
            row={'Field1':title,'Field2':'Иванов И.И.','Field3_text':'Журнал','Field3_links':'','Field4':'2020',
                 '_csv':'metadata.csv','_record':1,'_title_key':canonical(title)[0]}
            record,reason=annotate(path,root,[row],{})
            self.assertIsNone(reason)
            self.assertEqual(record['fields']['abstract']['spans'][0]['text'],abstract)
            self.assertIn('unmarked_abstract_inferred_review_required',record['review']['flags'])
            self.assertFalse(record['review']['training_gold'])


if __name__=='__main__':unittest.main()
