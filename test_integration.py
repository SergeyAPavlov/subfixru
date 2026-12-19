# -*- coding: utf-8 -*-
"""Интеграционные тесты subfix на реальных ffmpeg/ffprobe/mkvpropedit.

Если ffmpeg не найден — тесты пропускаются (skipped).
"""

import contextlib
import io
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import subfix  # noqa: E402
from test_subfix import ASS_RU, ASS_UK, EN_TEXT, RU_TEXT  # noqa: E402

TOOLS = subfix.discover_tools(type('NS', (), {})())
HAVE_FFMPEG = bool(TOOLS.ffmpeg and TOOLS.ffprobe)
skip_no_ffmpeg = unittest.skipUnless(HAVE_FFMPEG, 'нужен ffmpeg/ffprobe в системе')


def run_ffmpeg(args: list[str]) -> None:
    cmd = [TOOLS.ffmpeg, '-v', 'error', '-y', '-nostdin'] + args
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        raise AssertionError(f'ffmpeg упал: {proc.stderr.decode("utf-8", "replace")}')


def run_subfix(argv: list[str]) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = subfix.main(argv)
    return rc, buf.getvalue()


def probe_subs(path: Path) -> list[subfix.SubTrack]:
    return subfix.list_sub_tracks(subfix.ffprobe_json(TOOLS, path))


def probe_attachments(path: Path) -> list[str]:
    info = subfix.ffprobe_json(TOOLS, path)
    return [str((s.get('tags') or {}).get('filename') or '')
            for s in info.get('streams', []) if s.get('codec_type') == 'attachment']


@skip_no_ffmpeg
class IntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._base_tmp = tempfile.TemporaryDirectory()
        cls.base_mkv = Path(cls._base_tmp.name) / 'base.mkv'
        run_ffmpeg(['-f', 'lavfi', '-i', 'testsrc=duration=2:size=160x120:rate=10',
                    '-f', 'lavfi', '-i', 'sine=frequency=440:duration=2',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-preset', 'ultrafast',
                    '-c:a', 'aac', '-shortest', str(cls.base_mkv)])

    @classmethod
    def tearDownClass(cls):
        cls._base_tmp.cleanup()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    # --- вспомогательные заготовки ---------------------------------------- #

    def copy_base(self, name: str) -> Path:
        dst = self.root / name
        shutil.copyfile(self.base_mkv, dst)
        return dst

    def make_mkv_with_two_subs(self) -> Path:
        eng = self.root / '_src_eng.srt'
        eng.write_text(EN_TEXT, encoding='utf-8')
        rus = self.root / '_src_rus.ass'
        rus.write_text(ASS_RU, encoding='utf-8')
        movie = self.root / 'Movie (2020) [BDRip].mkv'
        run_ffmpeg(['-i', str(self.base_mkv), '-i', str(eng), '-i', str(rus),
                    '-map', '0', '-map', '1', '-map', '2', '-c', 'copy',
                    '-c:s:0', 'srt', '-c:s:1', 'ass',
                    '-metadata:s:s:0', 'language=eng', '-metadata:s:s:1', 'language=und',
                    '-disposition:s:0', 'default', '-disposition:s:1', '0',
                    str(movie)])
        eng.unlink()
        rus.unlink()
        return movie

    def make_mp4(self, name: str) -> Path:
        dst = self.root / name
        run_ffmpeg(['-i', str(self.base_mkv), '-c', 'copy', str(dst)])
        return dst


    # --- тесты ------------------------------------------------------------- #

    def test_mkv_embedded_tracks(self):
        movie = self.make_mkv_with_two_subs()
        before = probe_subs(movie)
        self.assertEqual(before[0].language, 'eng')
        self.assertIn(before[1].language, ('', 'und'))
        self.assertTrue(before[0].default)

        rc, out = run_subfix([str(movie)])
        self.assertEqual(rc, 0, out)
        after = probe_subs(movie)
        self.assertEqual(len(after), 2)
        self.assertEqual(after[0].language, 'eng')
        self.assertFalse(after[0].default)
        self.assertEqual(after[1].language, 'rus')
        self.assertTrue(after[1].default)
        # повторный запуск — без изменений
        res = subfix.process_file(movie, TOOLS, subfix.Options())
        self.assertEqual(res.status, 'unchanged', res.notes)

    def test_mkv_external_ass_with_fonts(self):
        movie = self.copy_base('Show - 01 (BDRip 1080p).mkv')
        variant = self.root / 'Rus Sub by A-D Team' / 'Show - 01 (BDRip 1080p).ass'
        variant.parent.mkdir()
        variant.write_text(ASS_RU, encoding='utf-8')
        fonts = self.root / 'Fonts'
        fonts.mkdir()
        (fonts / 'SomeFont.ttf').write_bytes(b'\x00\x01\x00\x00')
        (fonts / 'readme.txt').write_text('не шрифт')

        rc, out = run_subfix([str(self.root)])
        self.assertEqual(rc, 0, out)
        subs = probe_subs(movie)
        self.assertEqual(len(subs), 1)
        self.assertEqual(subs[0].codec, 'ass')
        self.assertEqual(subs[0].language, 'rus')
        self.assertTrue(subs[0].default)
        self.assertIn('Rus Sub by A-D Team', subs[0].title)
        self.assertEqual(probe_attachments(movie), ['SomeFont.ttf'])

    def test_mp4_external_srt_mov_text(self):
        movie = self.make_mp4('Clip (2021).mp4')
        (self.root / 'Clip (2021).srt').write_text(RU_TEXT, encoding='utf-8')
        rc, out = run_subfix([str(movie)])
        self.assertEqual(rc, 0, out)
        self.assertTrue(movie.exists())
        self.assertFalse((self.root / 'Clip (2021).mkv').exists())
        subs = probe_subs(movie)
        self.assertEqual(len(subs), 1)
        self.assertEqual(subs[0].codec, 'mov_text')
        self.assertEqual(subs[0].language, 'rus')
        self.assertTrue(subs[0].default)

    def test_mp4_external_ass_creates_mkv(self):
        movie = self.make_mp4('Clip (2022).mp4')
        (self.root / 'Clip (2022).ass').write_text(ASS_RU, encoding='utf-8')
        rc, out = run_subfix([str(movie)])
        self.assertEqual(rc, 0, out)
        target = self.root / 'Clip (2022).mkv'
        self.assertTrue(target.exists())
        subs = probe_subs(target)
        self.assertEqual([t.codec for t in subs], ['ass'])
        self.assertEqual(subs[0].language, 'rus')
        self.assertTrue(subs[0].default)
        self.assertEqual(probe_subs(movie), [])  # исходный mp4 не тронут

    def test_dry_run_does_not_touch_file(self):
        movie = self.make_mkv_with_two_subs()
        raw_before = movie.read_bytes()
        rc, out = run_subfix([str(movie), '--dry-run'])
        self.assertEqual(rc, 0, out)
        self.assertEqual(movie.read_bytes(), raw_before)
        self.assertIn('будет изменён', out)

    def test_external_ukrainian_rejected(self):
        movie = self.copy_base('Show - 02.mkv')
        (self.root / 'Show - 02.ass').write_text(ASS_UK, encoding='utf-8')
        res = subfix.process_file(movie, TOOLS, subfix.Options())
        self.assertEqual(res.status, 'skipped')
        self.assertTrue(any('uk' in n for n in res.notes), res.notes)
        self.assertEqual(probe_subs(movie), [])

    def test_no_video_stream_skipped(self):
        audio_only = self.root / 'audio.mkv'
        run_ffmpeg(['-f', 'lavfi', '-i', 'sine=frequency=440:duration=1',
                    '-c:a', 'aac', str(audio_only)])
        res = subfix.process_file(audio_only, TOOLS, subfix.Options())
        self.assertEqual(res.status, 'skipped')
        self.assertTrue(any('видеопоток' in n for n in res.notes), res.notes)


if __name__ == '__main__':
    unittest.main(verbosity=2)

