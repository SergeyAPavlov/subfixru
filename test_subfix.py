# -*- coding: utf-8 -*-
"""Юнит-тесты для subfix: только чистая логика (ffmpeg не требуется)."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import subfix  # noqa: E402

RU_TEXT = (
    '1\n00:00:01,000 --> 00:00:03,000\n'
    'Привет! Как дела? Давно не виделись, рассказывай, что нового.\n\n'
    '2\n00:00:04,000 --> 00:00:06,500\n'
    'Всё хорошо, спасибо. Работаю над новым проектом, скоро покажу результат.\n\n'
)
UK_TEXT = (
    '1\n00:00:01,000 --> 00:00:03,000\n'
    'Їжак їв яблуко, а єнот спостерігав. Це їхня єдина зустріч у цьому році.\n\n'
)
BE_TEXT = (
    '1\n00:00:01,000 --> 00:00:03,000\n'
    'Беларуская мова мае літару ў: воўк, траўка, жоўты колер. Гэта ўжо дакладна вядома.\n\n'
)
SR_TEXT = (
    '1\n00:00:01,000 --> 00:00:03,000\n'
    'Ђак је ишао у школу. Љубав, њива, ћутање, џеп, јабука и остале речи.\n\n'
)
UA_NO_MARKERS = (
    '1\n00:00:01,000 --> 00:00:03,000\n'
    'Цікавий текст про нові ідеї та інші речі, які іноді існують поруч із нами.\n\n'
)
EN_TEXT = (
    '1\n00:00:01,000 --> 00:00:03,000\n'
    'Hello there, this is a simple English subtitle sample with plenty of words in it.\n\n'
)

ASS_HEADER = (
    '[Script Info]\nScriptType: v4.00+\n\n[Events]\n'
    'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
)
ASS_RU = ASS_HEADER + (
    'Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,Привет! Как дела? Давно не виделись, рассказывай.\n'
    'Dialogue: 0,0:00:04.00,0:00:06.50,Default,,0,0,0,,Всё хорошо, спасибо. Работаю над новым проектом.\n'
)
ASS_UK = ASS_HEADER + (
    'Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,Їжак їв яблуко, а єнот спостерігав за ним.\n'
    'Dialogue: 0,0:00:04.00,0:00:06.50,Default,,0,0,0,,Це їхня єдина зустріч у цьому році, на жаль.\n'
)


class ClassifyTextTest(unittest.TestCase):
    def test_russian(self):
        self.assertEqual(subfix.classify_text(RU_TEXT).verdict, 'ru')

    def test_ukrainian(self):
        self.assertEqual(subfix.classify_text(UK_TEXT).verdict, 'uk')

    def test_belarusian(self):
        self.assertEqual(subfix.classify_text(BE_TEXT).verdict, 'be')

    def test_serbian(self):
        self.assertEqual(subfix.classify_text(SR_TEXT).verdict, 'sr')

    def test_cyrillic_with_i_is_not_russian(self):
        self.assertEqual(subfix.classify_text(UA_NO_MARKERS).verdict, 'other-cyrillic')

    def test_english(self):
        self.assertEqual(subfix.classify_text(EN_TEXT).verdict, 'latin')

    def test_too_little_text(self):
        self.assertEqual(subfix.classify_text('Привет').verdict, 'unknown')

    def test_ass_strip_and_classify(self):
        ass = ASS_HEADER + (
            'Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,{\\pos(640,900)}Привет! Как дела?\n'
            'Dialogue: 0,0:00:04.00,0:00:06.00,Default,,0,0,0,,'
            'Всё отлично, спасибо большое за поддержку и за новый проект!\n'
        )
        stripped = subfix.strip_sub_text(ass, 'ass')
        self.assertNotIn('ScriptType', stripped)
        self.assertNotIn('\\pos', stripped)
        self.assertEqual(subfix.classify_text(stripped).verdict, 'ru')
        # заголовок ASS на латинице не должен «перебивать» русские реплики
        self.assertEqual(subfix.classify_text(subfix.strip_sub_text(ASS_RU, 'ass')).verdict, 'ru')


class DecodeTextTest(unittest.TestCase):
    def test_utf8(self):
        self.assertEqual(subfix.decode_text_bytes(RU_TEXT.encode('utf-8')), (RU_TEXT, 'utf-8'))

    def test_utf8_bom(self):
        self.assertEqual(subfix.decode_text_bytes(RU_TEXT.encode('utf-8-sig')), (RU_TEXT, 'utf-8-sig'))

    def test_utf16(self):
        self.assertEqual(subfix.decode_text_bytes(RU_TEXT.encode('utf-16')), (RU_TEXT, 'utf-16'))

    def test_cp1251(self):
        self.assertEqual(subfix.decode_text_bytes(RU_TEXT.encode('cp1251')), (RU_TEXT, 'cp1251'))

    def test_cp866(self):
        self.assertEqual(subfix.decode_text_bytes(RU_TEXT.encode('cp866')), (RU_TEXT, 'cp866'))


class LangFromTokensTest(unittest.TestCase):
    def test_russian_tokens(self):
        for name in ('Rus Sub by A-D Team', 'Russian', 'movie.rus', 'Русские субтитры',
                     '[Rus] Show - 01', 'Anime_ru_sub'):
            self.assertEqual(subfix.lang_from_tokens(name), 'ru', name)

    def test_other_tokens(self):
        self.assertEqual(subfix.lang_from_tokens('movie.en'), 'en')
        self.assertEqual(subfix.lang_from_tokens('Show - 01 [JP]'), 'ja')
        self.assertEqual(subfix.lang_from_tokens('English'), 'en')

    def test_no_tokens(self):
        self.assertIsNone(subfix.lang_from_tokens('Shirobako - 01 (BDRip 1080p)'))
        self.assertIsNone(subfix.lang_from_tokens(''))


class MatchAndCuesTest(unittest.TestCase):
    def test_match_exact_and_suffix(self):
        self.assertEqual(subfix.sub_matches_video(Path('Show - 01.ass'), 'show - 01'), '')
        self.assertEqual(subfix.sub_matches_video(Path('Show - 01.rus.srt'), 'show - 01'), 'rus')
        self.assertIsNone(subfix.sub_matches_video(Path('Show - 02.ass'), 'show - 01'))
        self.assertIsNone(subfix.sub_matches_video(Path('Show - 010.ass'), 'show - 01'))

    def test_count_cues(self):
        self.assertEqual(subfix.count_cues(RU_TEXT, 'srt'), 2)
        self.assertEqual(subfix.count_cues('Dialogue: 1\nDialogue: 2\n', 'ass'), 2)
        self.assertEqual(subfix.count_cues('нет реплик', 'srt'), 0)


class SingleTrackRuleTest(unittest.TestCase):
    def setUp(self):
        self.tools = subfix.Tools(ffmpeg=None, ffprobe=None, mkvpropedit=None)

    def test_bitmap_single_track_assumed_russian(self):
        tracks = [subfix.SubTrack(0, 'hdmv_pgs_subtitle', '', '', False, False)]
        decisions = subfix.detect_tracks(self.tools, Path('x.mkv'), tracks, subfix.Options())
        self.assertTrue(decisions[0].is_ru)

    def test_single_track_rule_can_be_disabled(self):
        tracks = [subfix.SubTrack(0, 'hdmv_pgs_subtitle', '', '', False, False)]
        decisions = subfix.detect_tracks(self.tools, Path('x.mkv'), tracks,
                                         subfix.Options(single_is_russian=False))
        self.assertFalse(decisions[0].is_ru)

    def test_force_track(self):
        tracks = [
            subfix.SubTrack(0, 'ass', 'eng', 'English', True, False),
            subfix.SubTrack(1, 'ass', 'fre', 'French', False, False),
        ]
        decisions = subfix.detect_tracks(self.tools, Path('x.mkv'), tracks, subfix.Options(force_track=1))
        self.assertFalse(decisions[0].is_ru)
        self.assertTrue(decisions[1].is_ru)
        self.assertEqual(subfix.choose_best(tracks, decisions).index, 1)

    def test_english_tag_with_russian_title_is_russian(self):
        tracks = [
            subfix.SubTrack(0, 'ass', 'eng', 'English', True, False),
            subfix.SubTrack(1, 'ass', 'und', 'Русские субтитры', False, False),
        ]
        decisions = subfix.detect_tracks(self.tools, Path('x.mkv'), tracks, subfix.Options())
        self.assertFalse(decisions[0].is_ru)
        self.assertTrue(decisions[1].is_ru)
        self.assertEqual(subfix.choose_best(tracks, decisions).index, 1)

    def test_choose_best_prefers_tag_then_default(self):
        tracks = [
            subfix.SubTrack(0, 'ass', '', 'Russian', False, False),
            subfix.SubTrack(1, 'ass', 'rus', '', True, False),
            subfix.SubTrack(2, 'ass', 'rus', '', False, False),
        ]
        decisions = [subfix.TrackDecision(0, 5.0, True, ''),
                     subfix.TrackDecision(1, 10.0, True, ''),
                     subfix.TrackDecision(2, 10.0, True, '')]
        self.assertEqual(subfix.choose_best(tracks, decisions).index, 1)


class ExternalSearchTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.video = self.root / 'Shirobako - 01 (BDRip 1080p).mkv'
        self.video.write_bytes(b'\x1aE\xdf\xa3')
        self.sidecar = self.root / 'Shirobako - 01 (BDRip 1080p).ass'
        self.sidecar.write_text(ASS_RU, encoding='utf-8')
        self.other = self.root / 'Shirobako - 02 (BDRip 1080p).ass'
        self.other.write_text(ASS_RU, encoding='utf-8')
        self.variant_a = self.root / 'Rus Sub by A-D Team' / self.sidecar.name
        self.variant_b = self.root / 'Rus Sub by Jaga & Zorlin' / self.sidecar.name
        for v, enc in ((self.variant_a, 'utf-8'), (self.variant_b, 'cp1251')):
            v.parent.mkdir(parents=True, exist_ok=True)
            v.write_text(ASS_RU, encoding=enc)
        self.deep = self.root / 'lvl1' / 'lvl2' / 'lvl3' / self.sidecar.name
        self.deep.parent.mkdir(parents=True, exist_ok=True)
        self.deep.write_text(ASS_RU, encoding='utf-8')

    def tearDown(self):
        self._tmp.cleanup()

    def test_finds_sidecar_and_variants(self):
        found = subfix.find_external_subs(self.video, 3, subfix.SUB_EXTS)
        got = {p.relative_to(self.root): m for p, m in found}
        self.assertEqual(got[Path(self.sidecar.name)], 'same-folder')
        self.assertEqual(got[self.variant_a.relative_to(self.root)], 'subfolder')
        self.assertEqual(got[self.variant_b.relative_to(self.root)], 'subfolder')
        self.assertNotIn(Path(self.other.name), got)
        self.assertEqual(Path(found[0][0]), self.sidecar)  # файл рядом с видео — первым

    def test_depth_limit(self):
        found3 = {str(p) for p, _ in subfix.find_external_subs(self.video, 3, subfix.SUB_EXTS)}
        self.assertIn(str(self.deep), found3)  # lvl1/lvl2/lvl3 — это глубина 3
        self.deep2 = self.deep.parent / 'lvl4' / self.sidecar.name
        self.deep2.parent.mkdir(parents=True, exist_ok=True)
        self.deep2.write_text(RU_TEXT, encoding='utf-8')
        found3 = {str(p) for p, _ in subfix.find_external_subs(self.video, 3, subfix.SUB_EXTS)}
        self.assertNotIn(str(self.deep2), found3)
        found4 = {str(p) for p, _ in subfix.find_external_subs(self.video, 4, subfix.SUB_EXTS)}
        self.assertIn(str(self.deep2), found4)

    def test_inspect_cp1251_variant(self):
        ext = subfix.inspect_external(self.variant_b, self.video, 'subfolder')
        self.assertEqual(ext.encoding, 'cp1251')
        self.assertEqual(ext.lang, 'ru')       # из имени папки «Rus Sub by ...»
        self.assertEqual(ext.fmt, 'ass')
        self.assertEqual(ext.cues, 2)
        self.assertEqual(ext.name, str(self.variant_b.relative_to(self.root)))

    def test_inspect_lang_from_content(self):
        plain = self.root / (self.video.stem + '.ass')
        plain.write_text(ASS_UK, encoding='utf-8')
        ext = subfix.inspect_external(plain, self.video, 'same-folder')
        self.assertEqual(ext.lang, 'uk')
        self.assertEqual(ext.verdict, 'uk')
        self.assertEqual(ext.cues, 2)

    def test_inspect_lang_hint_from_name(self):
        en_sub = self.root / (self.video.stem + '.en.srt')
        en_sub.write_text(EN_TEXT, encoding='utf-8')
        ext = subfix.inspect_external(en_sub, self.video, 'same-folder')
        self.assertEqual(ext.lang, 'en')

    def test_find_fonts(self):
        fonts_dir = self.root / 'Fonts'
        fonts_dir.mkdir()
        (fonts_dir / 'SomeFont.ttf').write_bytes(b'\x00\x01\x00\x00')
        (fonts_dir / 'readme.txt').write_text('not a font')
        fonts = subfix.find_fonts(self.video, [])
        self.assertEqual([f.name for f in fonts], ['SomeFont.ttf'])


class CollectFilesTest(unittest.TestCase):
    def test_collect_and_skip_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'a.mkv').write_bytes(b'x')
            (root / 'b.srt').write_text('x')
            (root / '~uTorrentPartFile_1.dat').write_bytes(b'x')
            sub = root / 'sub'
            sub.mkdir()
            (sub / 'c.mp4').write_bytes(b'x')
            files, problems = subfix.collect_files([str(root)], subfix.Options(recurse=False))
            self.assertEqual([f.name for f in files], ['a.mkv'])
            self.assertTrue(any('незавершённый' in p for p in problems))
            files, _ = subfix.collect_files([str(root)], subfix.Options(recurse=True))
            self.assertEqual(sorted(f.name for f in files), ['a.mkv', 'c.mp4'])
            files, _ = subfix.collect_files([str(root)],
                                            subfix.Options(recurse=True, exts=('.mkv', '.mp4')))
            self.assertEqual(sorted(f.name for f in files), ['a.mkv', 'c.mp4'])

    def test_missing_path(self):
        files, problems = subfix.collect_files(['Z:/nope/nope.mkv'], subfix.Options())
        self.assertEqual(files, [])
        self.assertTrue(problems)


class HelpersTest(unittest.TestCase):
    def test_parse_exts(self):
        self.assertEqual(subfix.parse_exts('mkv, .MP4'), ('.mkv', '.mp4'))

    def test_language_matches(self):
        self.assertTrue(subfix.language_matches('rus', 'rus'))
        self.assertTrue(subfix.language_matches('ru', 'rus'))
        self.assertTrue(subfix.language_matches('eng', 'en'))
        self.assertFalse(subfix.language_matches('eng', 'rus'))
        self.assertTrue(subfix.language_matches('', ''))

    def test_track_action_describe(self):
        act = subfix.TrackAction(index=1, codec='ass', language='eng', title='Rus', default=True,
                                 set_tag=True, set_default=1)
        self.assertTrue(act.changed())
        text = act.describe()
        self.assertIn('s1', text)
        self.assertIn('язык → rus', text)
        self.assertIn('default → 1', text)

    def test_op_result_defaults(self):
        res = subfix.OpResult(ok=True)
        self.assertEqual(res.actions, [])
        self.assertEqual(res.error, '')


if __name__ == '__main__':
    unittest.main(verbosity=2)



