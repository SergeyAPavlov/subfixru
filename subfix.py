#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
subfix — приводит субтитры видеофайлов к русскому языку.

Что делает:
  1. Если в контейнере УЖЕ есть дорожки субтитров — определяет русскую дорожку
     (по тегу языка, имени дорожки и содержимому) и:
       * проставляет ей тег языка `rus` (ISO 639-2),
       * делает её дорожкой по умолчанию (flag-default=1), снимая default с остальных.
     MKV правятся на месте через mkvpropedit (мгновенно, без пересборки);
     MP4/M4V/MOV/WebM — быстрым remux без перекодирования (ffmpeg -c copy).
  2. Если в контейнере НЕТ субтитров — ищет внешние .ass/.srt/.ssa рядом с видео
     и в подпапках папки видео, вшивает русские субтитры в контейнер
     (MKV/WebM — как есть + шрифты из fonts/Fonts; MP4 — .srt в mov_text,
     .ass — remux всего файла в .mkv, т.к. MP4 не хранит стили ASS).
  3. AVI/TS/M2TS — только отчёт (эти контейнеры не умеют хранить ass/srt).

Зависимости: Python 3.9+ (только stdlib), ffmpeg/ffprobe и (для MKV) mkvpropedit из MKVToolNix.
Бинарники ищутся в PATH, затем в путях winget-пакетов ffmpeg и в C:\\Program Files\\MKVToolNix;
можно указать явно: --ffmpeg, --ffprobe, --mkvpropedit.

Примеры:
  py subfix.py "D:\\Torrents\\Shirobako (BDRip)" --recurse --dry-run
  py subfix.py "D:\\Video\\movie.mkv" --backup
  py subfix.py "D:\\Torrents" --recurse --report-json report.json

Примечание (Windows/PowerShell): скрипт печатает в UTF-8. Если при перенаправлении вывода
в конвейер PowerShell русский текст выглядит «крякозябрами», выполните в сессии
`[Console]::OutputEncoding = [Text.Encoding]::UTF8` или используйте --report-json (JSON в UTF-8).
"""

from __future__ import annotations

import argparse
import codecs
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

# --------------------------------------------------------------------------- #
# Константы
# --------------------------------------------------------------------------- #

VIDEO_EXTS = ('.mkv', '.webm', '.mp4', '.m4v', '.mov', '.avi', '.ts', '.m2ts', '.mts')
MATROSKA_EXTS = ('.mkv', '.webm')
MP4_EXTS = ('.mp4', '.m4v', '.mov')
OPAQUE_EXTS = ('.avi', '.ts', '.m2ts', '.mts')
SUB_EXTS = ('.ass', '.srt', '.ssa')
FONT_EXTS = ('.ttf', '.otf', '.ttc', '.otc')
FONT_DIR_NAMES = frozenset({'fonts', 'font', 'шрифты'})
FONT_MIME = {
    '.ttf': 'application/x-truetype-font',
    '.ttc': 'application/x-truetype-font',
    '.otf': 'application/vnd.ms-opentype',
    '.otc': 'application/vnd.ms-opentype',
}

TEXT_SUB_CODECS = frozenset({
    'subrip', 'srt', 'ass', 'ssa', 'webvtt', 'mov_text', 'text', 'microdvd',
    'jacosub', 'sami', 'realtext', 'stl', 'subviewer', 'subviewer1', 'vplayer',
    'mpl2', 'pjs',
})

RU_LANG_CODES = frozenset({'ru', 'rus', 'russian', 'рус', 'русский'})

# токены имён файлов/папок -> код языка
OTHER_LANG_TOKENS: dict[str, frozenset[str]] = {
    'en': frozenset({'en', 'eng', 'english', 'англ', 'английский'}),
    'ja': frozenset({'jp', 'jpn', 'jap', 'japanese', 'яп', 'японский'}),
    'fr': frozenset({'fr', 'fre', 'fra', 'french', 'фр', 'французский'}),
    'de': frozenset({'de', 'ger', 'deu', 'german', 'нем', 'немецкий'}),
    'es': frozenset({'es', 'spa', 'esp', 'spanish', 'исп', 'испанский'}),
    'it': frozenset({'it', 'ita', 'italian', 'итал', 'итальянский'}),
    'pl': frozenset({'pl', 'pol', 'polish', 'пол', 'польский'}),
    'pt': frozenset({'pt', 'por', 'portuguese', 'порт'}),
    'zh': frozenset({'zh', 'chi', 'zho', 'chs', 'cht', 'chinese', 'cn'}),
    'ko': frozenset({'ko', 'kor', 'korean'}),
    'uk': frozenset({'uk', 'ukr', 'ukrainian', 'укр'}),
    'be': frozenset({'be', 'bel', 'belarusian', 'бел'}),
    'sr': frozenset({'sr', 'srp', 'serbian', 'серб'}),
}

LANG_TO_ISO639_2: dict[str, str] = {
    'ru': 'rus', 'en': 'eng', 'ja': 'jpn', 'fr': 'fre', 'de': 'ger',
    'es': 'spa', 'it': 'ita', 'pl': 'pol', 'pt': 'por', 'zh': 'chi',
    'ko': 'kor', 'uk': 'ukr', 'be': 'bel', 'sr': 'srp',
}

_UK_MARKERS = frozenset('їєґ')
_BE_MARKER = 'ў'
_SR_MARKERS = frozenset('ђјљњћџ')   # сербские буквы (без обычной «у»!)
_UA_BE_MARKER = 'і'

# --------------------------------------------------------------------------- #
# Эвристика языка текста
# --------------------------------------------------------------------------- #


@dataclass
class TextLanguage:
    verdict: str          # 'ru' | 'uk' | 'be' | 'sr' | 'other-cyrillic' | 'latin' | 'unknown'
    cyrillic_ratio: float
    letters: int
    detail: str


def letter_stats(text: str) -> dict[str, int]:
    """Считает буквы: кириллица/латиница и маркеры украинского/белорусского/сербского."""
    cyr = lat = uk = be = sr = uabe = 0
    for ch in text:
        if ch in _UK_MARKERS:
            uk += 1
            cyr += 1
        elif ch == _BE_MARKER:
            be += 1
            cyr += 1
        elif ch in _SR_MARKERS:
            sr += 1
            cyr += 1
        elif ch == _UA_BE_MARKER:
            uabe += 1
            cyr += 1
        elif '\u0400' <= ch <= '\u04ff':
            cyr += 1
        elif ch.isalpha():
            lat += 1
    return {'cyr': cyr, 'lat': lat, 'uk': uk, 'be': be, 'sr': sr, 'uabe': uabe}


def classify_text(text: str) -> TextLanguage:
    """Определяет язык субтитров по тексту (кириллица vs латиница + маркеры)."""
    st = letter_stats(text)
    total = st['cyr'] + st['lat']
    if total < 30:
        return TextLanguage('unknown', 0.0, total, f'слишком мало текста ({total} букв)')
    ratio = st['cyr'] / total
    if ratio < 0.30:
        return TextLanguage('latin', ratio, total, f'латиница ({ratio:.0%} кириллицы)')
    cyr = st['cyr']
    if st['sr'] >= 2 and st['sr'] / cyr >= 0.01:
        return TextLanguage('sr', ratio, total, 'кириллица с сербскими буквами')
    if st['uk'] >= 2 and st['uk'] / cyr >= 0.003:
        return TextLanguage('uk', ratio, total, 'кириллица с украинскими буквами')
    if st['be'] >= 2 and st['be'] / cyr >= 0.003:
        return TextLanguage('be', ratio, total, 'кириллица с белорусскими буквами')
    if st['uabe'] >= 2 and st['uabe'] / cyr >= 0.01:
        return TextLanguage('other-cyrillic', ratio, total, 'кириллица с буквой «і» — не русский')
    return TextLanguage('ru', ratio, total, f'русский текст ({ratio:.0%} кириллицы)')


_TOP_RU_LETTERS = frozenset('оеаинтсрвл')


def _decode_score(text: str) -> float:
    """Оценка «читаемости» текста: доля кириллицы среди букв × доля частых русских букв."""
    letters = [ch.lower() for ch in text if ch.isalpha()]
    if not letters:
        return 0.0
    cyr = [ch for ch in letters if '\u0400' <= ch <= '\u04ff']
    if not cyr:
        return 0.0
    top = sum(1 for ch in cyr if ch in _TOP_RU_LETTERS)
    return (len(cyr) / len(letters)) * (top / len(cyr))


def decode_text_bytes(data: bytes) -> tuple[str, str]:
    """Декодирует байты субтитров, перебирая кодировки. Возвращает (текст, кодировка)."""
    if data.startswith(codecs.BOM_UTF8):
        return data.decode('utf-8-sig', errors='replace'), 'utf-8-sig'
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode('utf-16', errors='replace'), 'utf-16'
    try:
        return data.decode('utf-8'), 'utf-8'
    except UnicodeDecodeError:
        pass
    # 8-битные кодировки: cp1251 декодирует почти любые байты, поэтому выбираем по «читаемости»
    best_text = ''
    best_enc = 'cp1251'
    best_score = -1.0
    for enc in ('cp1251', 'cp866'):
        try:
            candidate = data.decode(enc)
        except UnicodeDecodeError:
            continue
        score = _decode_score(candidate)
        if score > best_score:
            best_text, best_enc, best_score = candidate, enc, score
    if best_text:
        return best_text, best_enc
    return data.decode('utf-8', errors='replace'), 'utf-8?'


def lang_from_tokens(name: str) -> str | None:
    """Ищет код языка в имени файла/папки (rus, Russian, рус, eng, ...)."""
    if not name:
        return None
    tokens = [t for t in re.split(r'[^0-9A-Za-z\u0400-\u04ff]+', name.lower()) if t]
    for tok in tokens:
        if tok in ('ru', 'rus', 'russ', 'russian') or tok.startswith('рус'):
            return 'ru'
    for tok in tokens:
        for lang, toks in OTHER_LANG_TOKENS.items():
            if tok in toks:
                return lang
    return None


def count_cues(text: str, fmt: str) -> int:
    if fmt == 'ass':
        return len(re.findall(r'(?m)^\s*Dialogue:', text))
    return text.count('-->')


def strip_sub_text(text: str, fmt: str) -> str:
    """Оставляет только текст реплик: без заголовков ASS, таймкодов, тегов и номеров."""
    if fmt == 'ass':
        lines: list[str] = []
        for raw in text.splitlines():
            if raw.lstrip().startswith('Dialogue:'):
                parts = raw.split(',', 9)
                if len(parts) == 10:
                    lines.append(re.sub(r'\{[^}]*\}', '', parts[9]))
        return '\n'.join(lines)
    out: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.isdigit() or '-->' in line:
            continue
        out.append(re.sub(r'<[^>]+>|\{[^}]*\}', '', line))
    return '\n'.join(out)


# --------------------------------------------------------------------------- #
# Поиск инструментов (ffmpeg / ffprobe / mkvpropedit)
# --------------------------------------------------------------------------- #


@dataclass
class Tools:
    ffmpeg: str | None
    ffprobe: str | None
    mkvpropedit: str | None


def _which(name: str, override: str | None = None) -> str | None:
    if override:
        return override if Path(override).exists() else None
    found = shutil.which(name)
    if found:
        return found
    candidates: list[Path] = []
    if os.name == 'nt':
        if name in ('ffmpeg', 'ffprobe'):
            local = os.environ.get('LOCALAPPDATA', '')
            if local:
                root = Path(local) / 'Microsoft' / 'WinGet' / 'Packages'
                if root.is_dir():
                    candidates += sorted(root.glob(f'Gyan.FFmpeg*/**/bin/{name}.exe'))
                    candidates += sorted(root.glob(f'**/ffmpeg*/bin/{name}.exe'))
                candidates.append(Path(local) / 'Microsoft' / 'WinGet' / 'Links' / f'{name}.exe')
            candidates.append(Path(r'C:\ffmpeg\bin') / f'{name}.exe')
            candidates.append(Path(r'C:\ProgramData\chocolatey\bin') / f'{name}.exe')
        elif name in ('mkvpropedit', 'mkvmerge'):
            candidates.append(Path(r'C:\Program Files\MKVToolNix') / f'{name}.exe')
            candidates.append(Path(r'C:\Program Files (x86)\MKVToolNix') / f'{name}.exe')
            candidates.append(Path(r'C:\ProgramData\chocolatey\bin') / f'{name}.exe')
    else:
        candidates += [Path('/usr/bin') / name, Path('/usr/local/bin') / name]
    for cand in candidates:
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            continue
    return None


def discover_tools(ns: argparse.Namespace) -> Tools:
    return Tools(
        ffmpeg=_which('ffmpeg', getattr(ns, 'ffmpeg', None)),
        ffprobe=_which('ffprobe', getattr(ns, 'ffprobe', None)),
        mkvpropedit=_which('mkvpropedit', getattr(ns, 'mkvpropedit', None)),
    )


# --------------------------------------------------------------------------- #
# Запуск внешних программ и разбор ffprobe
# --------------------------------------------------------------------------- #


def dec(data: bytes | str | None) -> str:
    if data is None:
        return ''
    if isinstance(data, str):
        return data
    return data.decode('utf-8', errors='replace')


def run_cmd(cmd: list[str], timeout: float | None = None) -> tuple[int, str, str]:
    """Возвращает (код возврата, stdout, stderr). Никогда не бросает исключений."""
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           stdin=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        return 124, dec(exc.stdout), f'превышен таймаут {timeout} с'
    except OSError as exc:
        return 127, '', str(exc)
    return p.returncode, dec(p.stdout), dec(p.stderr)


class SubfixError(Exception):
    """Ошибка обработки одного файла."""


def ffprobe_json(tools: Tools, path: Path) -> dict:
    if not tools.ffprobe:
        raise SubfixError('ffprobe не найден (установите ffmpeg)')
    code, out, err = run_cmd(
        [tools.ffprobe, '-v', 'error', '-print_format', 'json', '-show_format', '-show_streams', str(path)],
        timeout=300,
    )
    if code != 0:
        raise SubfixError(f'ffprobe: {err.strip() or f"код {code}"}')
    try:
        return json.loads(out or '{}')
    except json.JSONDecodeError as exc:
        raise SubfixError(f'ffprobe вернул не-JSON: {exc}') from exc


@dataclass
class SubTrack:
    index: int            # 0-базовый номер среди субтитровых дорожек
    codec: str
    language: str
    title: str
    default: bool
    forced: bool


def list_sub_tracks(info: dict) -> list[SubTrack]:
    out: list[SubTrack] = []
    for stream in info.get('streams', []):
        if stream.get('codec_type') != 'subtitle':
            continue
        tags = {str(k).lower(): v for k, v in (stream.get('tags') or {}).items()}
        disp = stream.get('disposition') or {}
        out.append(SubTrack(
            index=len(out),
            codec=str(stream.get('codec_name') or ''),
            language=str(tags.get('language') or ''),
            title=str(tags.get('title') or ''),
            default=bool(disp.get('default', 0)),
            forced=bool(disp.get('forced', 0)),
        ))
    return out


def has_video_stream(info: dict) -> bool:
    for stream in info.get('streams', []):
        if stream.get('codec_type') != 'video':
            continue
        disp = stream.get('disposition') or {}
        if disp.get('attached_pic', 0):
            continue
        return True
    return False


def media_duration(info: dict) -> float:
    try:
        return float((info.get('format') or {}).get('duration') or 0.0)
    except (TypeError, ValueError):
        return 0.0


def extract_embedded_sample(tools: Tools, path: Path, sub_index: int,
                            max_bytes: int = 200_000, timeout: float = 90) -> str:
    """Читает первые ~200 КБ субтитров дорожки в формате SRT (ffmpeg конвертирует в UTF-8)."""
    if not tools.ffmpeg:
        return ''
    cmd = [tools.ffmpeg, '-v', 'error', '-nostdin', '-i', str(path),
           '-map', f'0:s:{sub_index}', '-f', 'srt', '-']
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL)
    except OSError:
        return ''
    data = b''
    try:
        while len(data) < max_bytes:
            chunk = proc.stdout.read(65536) if proc.stdout else b''
            if not chunk:
                break
            data += chunk
    finally:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=timeout)
        except Exception:
            pass
        try:
            if proc.stdout:
                proc.stdout.close()
        except OSError:
            pass
    return dec(data)


# --------------------------------------------------------------------------- #
# Определение русской дорожки среди встроенных субтитров
# --------------------------------------------------------------------------- #


@dataclass
class TrackDecision:
    index: int
    score: float
    is_ru: bool
    reason: str


def _decide_track(tools: Tools, path: Path, tr: SubTrack, opts: 'Options') -> TrackDecision:
    if opts.force_track is not None and tr.index == opts.force_track:
        return TrackDecision(tr.index, 100.0, True, 'указана в --force-track')
    score = 0.0
    reasons: list[str] = []
    lang = tr.language.strip().lower()
    if lang in RU_LANG_CODES:
        score += 10.0
        reasons.append(f'тег языка «{tr.language}»')
    elif lang and lang not in ('und', 'undefined', 'unknown'):
        score -= 1.0
        reasons.append(f'тег языка «{tr.language}» — не русский')
    title_lang = lang_from_tokens(tr.title) if tr.title else None
    if title_lang == 'ru':
        score += 5.0
        reasons.append(f'имя дорожки «{tr.title}»')
    elif title_lang:
        score -= 1.0
        reasons.append(f'имя дорожки «{tr.title}» — похоже на «{title_lang}»')
    if tr.codec in TEXT_SUB_CODECS and score < 10.0:
        cls = classify_text(extract_embedded_sample(tools, path, tr.index))
        if cls.verdict == 'ru':
            score += 6.0
            reasons.append(f'содержимое: {cls.detail}')
        elif cls.verdict == 'latin':
            score -= 3.0
            reasons.append(f'содержимое: {cls.detail}')
        elif cls.verdict in ('uk', 'be', 'sr', 'other-cyrillic'):
            score -= 2.0
            reasons.append(f'содержимое: {cls.detail}')
        else:
            reasons.append(f'содержимое: {cls.detail}')
    elif tr.codec not in TEXT_SUB_CODECS:
        reasons.append(f'растровые субтитры ({tr.codec}) — текст не проверить')
    if not reasons:
        reasons.append('признаков русского языка не найдено')
    return TrackDecision(tr.index, score, score >= 5.0, '; '.join(reasons))


def detect_tracks(tools: Tools, path: Path, tracks: list[SubTrack], opts: 'Options') -> list[TrackDecision]:
    decisions = [_decide_track(tools, path, tr, opts) for tr in tracks]
    if tracks and len(tracks) == 1 and opts.single_is_russian and not decisions[0].is_ru:
        decisions[0] = TrackDecision(0, 1.0, True, 'единственная дорожка субтитров')
    return decisions


def choose_best(tracks: list[SubTrack], decisions: list[TrackDecision]) -> TrackDecision | None:
    """Лучший кандидат: максимальный счёт; при равенстве — уже русский тег, затем default, затем индекс."""
    cands = [(tr, d) for tr, d in zip(tracks, decisions) if d.is_ru]
    if not cands:
        return None
    cands.sort(key=lambda pair: (
        -pair[1].score,
        0 if pair[0].language.strip().lower() in RU_LANG_CODES else 1,
        0 if pair[0].default else 1,
        pair[0].index,
    ))
    return cands[0][1]


# --------------------------------------------------------------------------- #
# Поиск внешних субтитров (когда в контейнере субтитров нет)
# --------------------------------------------------------------------------- #


@dataclass
class ExternalSub:
    path: Path
    name: str            # человекочитаемое имя (для title дорожки)
    fmt: str             # 'ass' | 'srt'
    lang: str            # код языка: 'ru', 'en', ..., 'und'
    verdict: str         # вердикт по содержимому
    detail: str
    encoding: str
    matched: str         # 'same-folder' | 'subfolder'
    cues: int
    size: int


def sub_matches_video(sub: Path, video_stem_low: str) -> str | None:
    """Возвращает языковой суффикс, если имя субтитра соответствует имени видео, иначе None."""
    stem_low = sub.stem.lower()
    if stem_low == video_stem_low:
        return ''
    if stem_low.startswith(video_stem_low + '.'):
        return stem_low[len(video_stem_low) + 1:]
    return None


def find_external_subs(video: Path, depth: int, exts: tuple[str, ...]) -> list[tuple[Path, str]]:
    """Ищет .ass/.srt/.ssa с тем же базовым именем в папке видео и её подпапках (до depth)."""
    base = video.parent
    stem_low = video.stem.lower()
    found: list[tuple[Path, str]] = []
    seen: set[str] = set()

    def scan(directory: Path, level: int) -> None:
        try:
            entries = sorted(directory.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return
        subdirs: list[Path] = []
        for entry in entries:
            try:
                is_dir = entry.is_dir()
            except OSError:
                continue
            if is_dir:
                name_low = entry.name.lower()
                if level < depth and name_low not in FONT_DIR_NAMES and not name_low.startswith('.'):
                    subdirs.append(entry)
                continue
            if entry.suffix.lower() not in exts:
                continue
            if sub_matches_video(entry, stem_low) is None:
                continue
            key = str(entry).lower()
            if key in seen:
                continue
            seen.add(key)
            found.append((entry, 'same-folder' if level == 0 else 'subfolder'))
        for sd in subdirs:
            scan(sd, level + 1)

    scan(base, 0)
    found.sort(key=lambda item: (0 if item[1] == 'same-folder' else 1, str(item[0]).lower()))
    return found


def inspect_external(sub_path: Path, video: Path, matched: str) -> ExternalSub | None:
    """Читает внешний файл субтитров, определяет формат/кодировку/язык/число реплик."""
    try:
        size = sub_path.stat().st_size
        data = sub_path.read_bytes()[:4_000_000]
    except OSError:
        return None
    text, encoding = decode_text_bytes(data)
    fmt = 'ass' if sub_path.suffix.lower() in ('.ass', '.ssa') else 'srt'
    cues = count_cues(text, fmt)
    cls = classify_text(strip_sub_text(text, fmt))

    # подсказка из имени файла и пути (папки-варианты вроде «Rus Sub by ...»)
    hint = lang_from_tokens(sub_path.stem)
    if hint is None:
        try:
            rel_parts = sub_path.relative_to(video.parent).parts[:-1]
        except ValueError:
            rel_parts = ()
        for part in reversed(rel_parts):
            hint = lang_from_tokens(part)
            if hint:
                break

    if hint:
        lang = hint
        detail = f'имя/папка: {lang}'
        if hint == 'ru' and cls.verdict not in ('ru', 'unknown'):
            detail += f'; содержимое: {cls.detail}'
        elif hint != 'ru' and cls.verdict == 'ru':
            detail += f'; но содержимое: {cls.detail}'
    elif cls.verdict in LANG_TO_ISO639_2:
        lang = cls.verdict
        detail = f'содержимое: {cls.detail}'
    else:
        lang = 'und'
        detail = f'содержимое: {cls.detail}'

    try:
        name = str(sub_path.relative_to(video.parent))
    except ValueError:
        name = sub_path.name
    return ExternalSub(
        path=sub_path, name=name, fmt=fmt, lang=lang, verdict=cls.verdict,
        detail=detail, encoding=encoding, matched=matched, cues=cues, size=size,
    )


def find_fonts(video: Path, externals: list[ExternalSub]) -> list[Path]:
    """Ищет папки fonts/Fonts рядом с видео и субтитрами и собирает шрифты для MKV-attachments."""
    roots: list[Path] = [video.parent] + [s.path.parent for s in externals]
    dirs: list[Path] = []
    seen_dirs: set[str] = set()
    for root in roots:
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir() and entry.name.lower() in FONT_DIR_NAMES:
                    key = str(entry).lower()
                    if key not in seen_dirs:
                        seen_dirs.add(key)
                        dirs.append(entry)
            except OSError:
                continue
    fonts: list[Path] = []
    seen_files: set[str] = set()
    for d in dirs:
        try:
            files = sorted(d.rglob('*'), key=lambda p: str(p).lower())
        except OSError:
            continue
        for f in files:
            try:
                if f.is_file() and f.suffix.lower() in FONT_EXTS:
                    key = str(f).lower()
                    if key not in seen_files and f.stat().st_size > 0:
                        seen_files.add(key)
                        fonts.append(f)
            except OSError:
                continue
    return fonts


# --------------------------------------------------------------------------- #
# Применение изменений: вспомогательное
# --------------------------------------------------------------------------- #


@dataclass
class TrackAction:
    index: int
    codec: str
    language: str          # текущий тег языка
    title: str
    default: bool
    set_tag: bool = False
    set_default: int | None = None
    target_lang: str = 'rus'

    def changed(self) -> bool:
        return self.set_tag or self.set_default is not None

    def describe(self) -> str:
        parts: list[str] = []
        if self.set_tag:
            parts.append(f'язык → {self.target_lang}')
        if self.set_default is not None:
            parts.append(f'default → {self.set_default}')
        info = f's{self.index} ({self.codec or "?"}, язык «{self.language or "—"}»'
        if self.title:
            info += f', имя «{self.title}»'
        info += ')'
        return f'{info}: ' + ', '.join(parts)


@dataclass
class OpResult:
    ok: bool
    actions: list[str] = field(default_factory=list)
    error: str = ''
    warnings: list[str] = field(default_factory=list)


def backup_file(path: Path) -> Path:
    bak = path.with_name(path.name + '.bak')
    if not bak.exists():
        shutil.copy2(path, bak)
    return bak


def make_temp_beside(path: Path, suffix: str) -> Path:
    fd, name = tempfile.mkstemp(prefix=path.stem + '.subfix-', suffix=suffix, dir=str(path.parent))
    os.close(fd)
    return Path(name)


def language_matches(got: str, want: str) -> bool:
    """Совпадение тега языка с учётом ru/rus и трёхбуквенных кодов."""
    g = (got or '').strip().lower()
    w = (want or '').strip().lower()
    if not w:
        return True
    if g == w:
        return True
    if g == w[:2] or w == g[:2]:
        return True
    return False


def verify_output(tools: Tools, out_path: Path, src_info: dict, expect_langs: list[str]) -> str | None:
    """Проверяет результат remux/mux через ffprobe. None — всё хорошо, иначе текст ошибки."""
    try:
        out_info = ffprobe_json(tools, out_path)
    except SubfixError as exc:
        return f'не удалось прочитать результат: {exc}'
    if not has_video_stream(out_info):
        return 'в результате нет видеопотока'
    subs = list_sub_tracks(out_info)
    if len(subs) != len(expect_langs):
        return f'ожидалось дорожек субтитров {len(expect_langs)}, получилось {len(subs)}'
    for got, want in zip(subs, expect_langs):
        if not language_matches(got.language, want):
            return f'у дорожки s{got.index} язык «{got.language}» вместо «{want}»'
    src_dur = media_duration(src_info)
    out_dur = media_duration(out_info)
    # субтитры могут выходить за конец видео, поэтому рост длительности контейнера допустим;
    # опасна только потеря длительности (обрезанное видео/звук)
    if src_dur and out_dur and out_dur < src_dur - max(2.0, src_dur * 0.01):
        return f'длительность уменьшилась ({src_dur:.1f} с → {out_dur:.1f} с)'
    return None


# --------------------------------------------------------------------------- #
# Применение изменений: правка существующих дорожек
# --------------------------------------------------------------------------- #


def apply_mkvpropedit(tools: Tools, path: Path, actions: list[TrackAction], opts: 'Options') -> OpResult:
    """MKV: правка тегов/флагов на месте, без пересборки."""
    described = [act.describe() for act in actions if act.changed()]
    if not tools.mkvpropedit:
        return OpResult(False, actions=described, error='mkvpropedit не найден (установите MKVToolNix)')
    if opts.dry_run:
        return OpResult(True, actions=described)
    cmd = [tools.mkvpropedit, str(path)]
    for act in actions:
        if not act.changed():
            continue
        if act.set_tag:
            cmd += ['--edit', f'track:s{act.index + 1}', '--set', f'language={act.target_lang}']
        if act.set_default is not None:
            cmd += ['--edit', f'track:s{act.index + 1}', '--set', f'flag-default={act.set_default}']
    if opts.backup:
        backup_file(path)
    code, out, err = run_cmd(cmd, timeout=1800)
    res = OpResult(ok=(code != 2), actions=described)
    if code == 2:
        res.error = (err or out).strip() or 'mkvpropedit завершился с ошибкой'
    elif code == 1:
        msg = (err or out).strip()
        if msg:
            res.warnings.append(msg)
    return res


def remux_existing_tracks(tools: Tools, path: Path, actions: list[TrackAction], src_info: dict,
                          opts: 'Options') -> OpResult:
    """MP4/M4V/MOV/WebM: remux без перекодирования с новыми тегами/флагами субтитров."""
    described = [act.describe() for act in actions if act.changed()]
    if not tools.ffmpeg:
        return OpResult(False, actions=described, error='ffmpeg не найден')
    if opts.dry_run:
        return OpResult(True, actions=described)
    suffix = path.suffix.lower()
    target_fmt = {'.mp4': 'mp4', '.m4v': 'mp4', '.mov': 'mov', '.webm': 'webm',
                  '.mkv': 'matroska'}.get(suffix, 'mp4')
    tmp = make_temp_beside(path, suffix)
    tail: list[str] = ['-map_metadata', '0', '-map_chapters', '0', '-c', 'copy']
    for act in actions:
        if not act.changed():
            continue
        if act.set_tag:
            tail += [f'-metadata:s:s:{act.index}', f'language={act.target_lang}']
        if act.set_default is not None:
            tail += [f'-disposition:s:{act.index}', 'default' if act.set_default else '0']
    fmt_args = ['-movflags', '+faststart'] if target_fmt in ('mp4', 'mov') else []
    attempts = [['-map', '0'], ['-map', '0:v?', '-map', '0:a?', '-map', '0:s?']]
    err = ''
    for maps in attempts:
        cmd = [tools.ffmpeg, '-v', 'error', '-y', '-nostdin', '-i', str(path)] + maps + tail \
            + fmt_args + ['-f', target_fmt, str(tmp)]
        code, out, e = run_cmd(cmd, timeout=7200)
        if code == 0:
            err = ''
            break
        err = (e or out).strip() or f'ffmpeg код {code}'
    if err:
        tmp.unlink(missing_ok=True)
        return OpResult(False, actions=described, error=f'ffmpeg remux: {err}')
    expect = [act.target_lang if act.set_tag else act.language for act in actions]
    verr = verify_output(tools, tmp, src_info, expect)
    if verr:
        tmp.unlink(missing_ok=True)
        return OpResult(False, actions=described, error=f'проверка результата: {verr}')
    if opts.backup:
        backup_file(path)
    os.replace(tmp, path)
    return OpResult(True, actions=described)


# --------------------------------------------------------------------------- #
# Применение изменений: вшивание внешних субтитров
# --------------------------------------------------------------------------- #


def prepare_sub_input(sub: ExternalSub, tmpdir: Path) -> Path:
    """Возвращает путь к файлу субтитров в UTF-8 (для cp1251 и т.п. делает копию в tmpdir)."""
    enc = (sub.encoding or 'utf-8').lower()
    if enc in ('utf-8', 'utf-8-sig'):
        return sub.path
    try:
        text, _ = decode_text_bytes(sub.path.read_bytes())
    except OSError:
        return sub.path
    out = tmpdir / (sub.path.stem + '.utf8' + sub.path.suffix)
    out.write_text(text, encoding='utf-8', newline='')
    return out


def _describe_externals(subs: list[ExternalSub], fonts: list[Path], dest: str) -> list[str]:
    out: list[str] = []
    for k, sub in enumerate(subs):
        default = ' + default' if k == 0 else ''
        out.append(f'+s{k}: {sub.name} [{sub.fmt}, {sub.detail}, реплик {sub.cues}]{default} → {dest}')
    if fonts:
        out.append(f'+ вложения: шрифтов {len(fonts)} (из fonts/)')
    return out


def mux_external_matroska(tools: Tools, video: Path, subs: list[ExternalSub], fonts: list[Path],
                          src_info: dict, opts: 'Options', target: Path) -> OpResult:
    """Вшивает внешние субтитры в MKV/WebM. target — файл-результат (видео или новый .mkv)."""
    dest = target.name if target.resolve() != video.resolve() else 'контейнер'
    described = _describe_externals(subs, fonts, dest)
    if not tools.ffmpeg:
        return OpResult(False, actions=described, error='ffmpeg не найден')
    if opts.dry_run:
        return OpResult(True, actions=described)
    is_webm = target.suffix.lower() == '.webm'
    tmpdir = Path(tempfile.mkdtemp(prefix='subfix-'))
    tmp = make_temp_beside(target, target.suffix)
    try:
        cmd = [tools.ffmpeg, '-v', 'error', '-y', '-nostdin', '-i', str(video)]
        for sub in subs:
            cmd += ['-i', str(prepare_sub_input(sub, tmpdir))]
        cmd += ['-map', '0']
        for k in range(len(subs)):
            cmd += ['-map', str(k + 1)]
        cmd += ['-map_metadata', '0', '-map_chapters', '0', '-c', 'copy']
        for k, sub in enumerate(subs):
            if is_webm:
                cmd += [f'-c:s:{k}', 'webvtt']
            iso = LANG_TO_ISO639_2.get(sub.lang, 'und')
            cmd += [f'-metadata:s:s:{k}', f'language={iso}']
            if sub.name:
                cmd += [f'-metadata:s:s:{k}', f'title={sub.name}']
            if opts.mode in ('both', 'default'):
                cmd += [f'-disposition:s:{k}', 'default' if k == 0 else '0']
        if not is_webm:
            for j, font in enumerate(fonts):
                mime = FONT_MIME.get(font.suffix.lower(), 'application/octet-stream')
                cmd += ['-attach', str(font), f'-metadata:s:t:{j}', f'mimetype={mime}',
                        f'-metadata:s:t:{j}', f'filename={font.name}']
        cmd += ['-f', 'webm' if is_webm else 'matroska', str(tmp)]
        code, out, err = run_cmd(cmd, timeout=10800)
        if code != 0:
            return OpResult(False, actions=described,
                            error=f'ffmpeg mux: {(err or out).strip() or f"код {code}"}')
        expect = ['' if LANG_TO_ISO639_2.get(sub.lang, 'und') == 'und' else LANG_TO_ISO639_2[sub.lang]
                  for sub in subs]
        verr = verify_output(tools, tmp, src_info, expect)
        if verr:
            return OpResult(False, actions=described, error=f'проверка результата: {verr}')
        same_target = target.resolve() == video.resolve()
        if same_target and opts.backup:
            backup_file(video)
        os.replace(tmp, target)
        return OpResult(True, actions=described)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def mux_external_mp4(tools: Tools, video: Path, subs: list[ExternalSub], src_info: dict,
                     opts: 'Options') -> OpResult:
    """Вшивает внешние субтитры в MP4/M4V/MOV как mov_text (стили ASS при этом теряются)."""
    suffix = video.suffix.lower()
    fmt = 'mov' if suffix == '.mov' else 'mp4'
    described = _describe_externals(subs, [], 'контейнер (mov_text)')
    warnings: list[str] = []
    if any(sub.fmt == 'ass' for sub in subs):
        warnings.append('ASS-субтитры конвертируются в mov_text: стили и позиционирование теряются')
    if not tools.ffmpeg:
        return OpResult(False, actions=described, error='ffmpeg не найден', warnings=warnings)
    if opts.dry_run:
        return OpResult(True, actions=described, warnings=warnings)
    tmpdir = Path(tempfile.mkdtemp(prefix='subfix-'))
    tmp = make_temp_beside(video, suffix)
    try:
        head = [tools.ffmpeg, '-v', 'error', '-y', '-nostdin', '-i', str(video)]
        for sub in subs:
            head += ['-i', str(prepare_sub_input(sub, tmpdir))]
        tail: list[str] = ['-map_metadata', '0', '-map_chapters', '0', '-c', 'copy']
        for k, sub in enumerate(subs):
            iso = LANG_TO_ISO639_2.get(sub.lang, 'und')
            tail += [f'-c:s:{k}', 'mov_text', f'-metadata:s:s:{k}', f'language={iso}']
            if sub.name:
                tail += [f'-metadata:s:s:{k}', f'title={sub.name}']
            if opts.mode in ('both', 'default'):
                tail += [f'-disposition:s:{k}', 'default' if k == 0 else '0']
        new_maps = [a for k in range(len(subs)) for a in ('-map', str(k + 1))]
        attempts = [['-map', '0'] + new_maps, ['-map', '0:v?', '-map', '0:a?'] + new_maps]
        err = ''
        for maps in attempts:
            cmd = head + maps + tail + ['-movflags', '+faststart', '-f', fmt, str(tmp)]
            code, out, e = run_cmd(cmd, timeout=10800)
            if code == 0:
                err = ''
                break
            err = (e or out).strip() or f'ffmpeg код {code}'
        if err:
            return OpResult(False, actions=described, error=f'ffmpeg mux: {err}', warnings=warnings)
        expect = ['' if LANG_TO_ISO639_2.get(sub.lang, 'und') == 'und' else LANG_TO_ISO639_2[sub.lang]
                  for sub in subs]
        verr = verify_output(tools, tmp, src_info, expect)
        if verr:
            return OpResult(False, actions=described, error=f'проверка результата: {verr}', warnings=warnings)
        if opts.backup:
            backup_file(video)
        os.replace(tmp, video)
        return OpResult(True, actions=described, warnings=warnings)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


# --------------------------------------------------------------------------- #
# Обработка файлов
# --------------------------------------------------------------------------- #


@dataclass
class Options:
    recurse: bool = False
    exts: tuple[str, ...] = VIDEO_EXTS
    mode: str = 'both'
    dry_run: bool = False
    backup: bool = False
    subs_search: bool = True
    subs_depth: int = 3
    subs_variants: str = 'all'
    embed_any_language: bool = False
    fonts: str = 'auto'
    mp4_ass_mode: str = 'to-mkv'
    force_track: int | None = None
    single_is_russian: bool = True
    verbose: bool = False
    report_json: str | None = None


@dataclass
class FileResult:
    path: Path
    status: str = 'skipped'   # changed | planned | unchanged | skipped | error
    tracks: list[str] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    error: str = ''


def _process_existing_tracks(path: Path, info: dict, tracks: list[SubTrack], tools: Tools,
                             opts: Options, res: FileResult) -> FileResult:
    decisions = detect_tracks(tools, path, tracks, opts)
    for tr, d in zip(tracks, decisions):
        mark = ' → РУССКАЯ' if d.is_ru else ''
        row = f's{tr.index} {tr.codec or "?"} язык=«{tr.language or "—"}»'
        if tr.title:
            row += f' имя=«{tr.title}»'
        row += f' default={int(tr.default)} forced={int(tr.forced)} — {d.reason}{mark}'
        res.tracks.append(row)
    best = choose_best(tracks, decisions)
    if best is None:
        res.status = 'skipped'
        res.notes.append('русская дорожка субтитров не найдена (нет ни тега, ни имени, ни русского текста)')
        return res

    actions: list[TrackAction] = []
    for tr, d in zip(tracks, decisions):
        act = TrackAction(index=tr.index, codec=tr.codec, language=tr.language,
                          title=tr.title, default=tr.default)
        if opts.mode in ('both', 'tag') and d.is_ru and tr.language.strip().lower() not in RU_LANG_CODES:
            act.set_tag = True
        if opts.mode in ('both', 'default'):
            if tr.index == best.index:
                if not tr.default:
                    act.set_default = 1
            elif tr.default:
                act.set_default = 0
        actions.append(act)
    if not any(a.changed() for a in actions):
        res.status = 'unchanged'
        res.notes.append(f'всё уже настроено: русская дорожка s{best.index} ({best.reason})')
        return res

    suffix = path.suffix.lower()
    if suffix == '.mkv' and tools.mkvpropedit:
        op = apply_mkvpropedit(tools, path, actions, opts)
    elif suffix in MATROSKA_EXTS or suffix in MP4_EXTS:
        if suffix == '.mkv':
            res.notes.append('mkvpropedit не найден — пересборка MKV через ffmpeg remux')
        op = remux_existing_tracks(tools, path, actions, info, opts)
    else:
        res.status = 'skipped'
        res.notes.append(f'контейнер {suffix}: правка тегов субтитров не поддерживается')
        return res

    res.actions = op.actions
    res.notes += op.warnings
    if not op.ok:
        res.status = 'error'
        res.error = op.error
        return res
    res.status = 'planned' if opts.dry_run else 'changed'
    return res


def _ask_variants(video: Path, candidates: list[ExternalSub]) -> list[ExternalSub]:
    """Интерактивный выбор вариантов субтитров (--subs-variants ask)."""
    if not sys.stdin or not sys.stdin.isatty():
        return candidates
    print(f'\nНайдено несколько вариантов субтитров для {video.name}:')
    for i, c in enumerate(candidates, 1):
        print(f'  [{i}] {c.name}  ({c.fmt}, {c.detail}, реплик {c.cues})')
    try:
        answer = input('Какие вшить? Номера через запятую или Enter — все: ').strip()
    except EOFError:
        return candidates
    if not answer:
        return candidates
    picked: list[ExternalSub] = []
    for part in answer.replace(' ', ',').split(','):
        if part.isdigit():
            idx = int(part) - 1
            if 0 <= idx < len(candidates) and candidates[idx] not in picked:
                picked.append(candidates[idx])
    return picked or candidates


def _process_external(path: Path, info: dict, tools: Tools, opts: Options, res: FileResult) -> FileResult:
    """В контейнере нет субтитров: ищем внешние .ass/.srt и вшиваем русские."""
    if not opts.subs_search:
        res.status = 'skipped'
        res.notes.append('в контейнере нет субтитров; поиск внешних отключён (--subs-search off)')
        return res
    found = find_external_subs(path, opts.subs_depth, SUB_EXTS)
    if not found:
        res.status = 'skipped'
        res.notes.append('в контейнере нет субтитров; внешних .ass/.srt в папке и подпапках '
                         f'(глубина {opts.subs_depth}) не найдено')
        return res

    candidates: list[ExternalSub] = []
    rejected: list[str] = []
    for sub_path, matched in found:
        ext = inspect_external(sub_path, path, matched)
        if ext is None:
            continue
        if ext.size < 50 or ext.cues <= 0:
            rejected.append(f'отклонён {ext.name}: пустой файл субтитров ({ext.size} байт, реплик {ext.cues})')
            continue
        if ext.lang == 'ru' or opts.embed_any_language:
            candidates.append(ext)
        else:
            rejected.append(f'отклонён {ext.name}: язык «{ext.lang}» ({ext.detail})')
    res.notes += rejected
    if not candidates:
        res.status = 'skipped'
        res.notes.append('подходящих русских внешних субтитров не найдено')
        return res

    chosen = candidates
    if opts.subs_variants == 'first':
        chosen = candidates[:1]
    elif opts.subs_variants == 'ask' and len(candidates) > 1:
        chosen = _ask_variants(path, candidates)

    suffix = path.suffix.lower()
    if suffix in OPAQUE_EXTS:
        res.status = 'skipped'
        res.notes.append(f'контейнер {suffix} не хранит ass/srt — вшивание невозможно; найдены внешние: '
                         + '; '.join(f'{c.name} [{c.detail}]' for c in candidates))
        res.notes.append('подсказка: можно перегнать в MKV: ffmpeg -i "<видео>" -i "<субтитры>" '
                         '-map 0 -map 1 -c copy -metadata:s:s:0 language=rus "<видео>.mkv"')
        return res

    if suffix in MATROSKA_EXTS:
        fonts = find_fonts(path, chosen) if (opts.fonts == 'auto' and suffix == '.mkv') else []
        op = mux_external_matroska(tools, path, chosen, fonts, info, opts, target=path)
    elif suffix in MP4_EXTS:
        use_mov_text = opts.mp4_ass_mode == 'mov_text' or all(c.fmt == 'srt' for c in chosen)
        if use_mov_text:
            op = mux_external_mp4(tools, path, chosen, info, opts)
        else:
            target = path.with_suffix('.mkv')
            if target.exists():
                res.status = 'skipped'
                res.notes.append(f'рядом уже существует {target.name} — пропуск '
                                 '(уберите его, если нужно пересобрать)')
                return res
            fonts = find_fonts(path, chosen) if opts.fonts == 'auto' else []
            op = mux_external_matroska(tools, path, chosen, fonts, info, opts, target=target)
    else:
        res.status = 'skipped'
        res.notes.append(f'контейнер {suffix} не поддерживается')
        return res

    res.actions = op.actions
    res.notes += op.warnings
    if not op.ok:
        res.status = 'error'
        res.error = op.error
        return res
    res.status = 'planned' if opts.dry_run else 'changed'
    return res


def process_file(path: Path, tools: Tools, opts: Options) -> FileResult:
    res = FileResult(path=path)
    try:
        info = ffprobe_json(tools, path)
    except SubfixError as exc:
        res.status = 'error'
        res.error = str(exc)
        return res
    if not has_video_stream(info):
        res.status = 'skipped'
        res.notes.append('в файле нет видеопотока — пропуск')
        return res
    tracks = list_sub_tracks(info)
    if tracks:
        return _process_existing_tracks(path, info, tracks, tools, opts, res)
    return _process_external(path, info, tools, opts, res)


# --------------------------------------------------------------------------- #
# Сбор файлов, отчёт, CLI
# --------------------------------------------------------------------------- #


def collect_files(paths: list[str], opts: Options) -> tuple[list[Path], list[str]]:
    files: list[Path] = []
    problems: list[str] = []
    seen: set[str] = set()
    exts = tuple(('.' + e.lower().lstrip('.')) for e in opts.exts)
    for raw in paths:
        p = Path(raw)
        if p.is_file():
            candidates = [p]
        elif p.is_dir():
            it = p.rglob('*') if opts.recurse else p.glob('*')
            candidates = [c for c in it if c.is_file()]
        else:
            problems.append(f'путь не найден: {raw}')
            continue
        for c in candidates:
            if c.name.startswith('~'):
                problems.append(f'пропущен незавершённый/служебный файл: {c}')
                continue
            if c.suffix.lower() not in exts:
                continue
            key = str(c.resolve()).lower()
            if key in seen:
                continue
            seen.add(key)
            files.append(c)
    files.sort(key=lambda x: str(x).lower())
    return files, problems


STATUS_ICON = {'changed': '✔', 'planned': '·', 'unchanged': '=', 'skipped': '–', 'error': '✖'}
STATUS_LABEL = {'changed': 'изменён', 'planned': 'будет изменён', 'unchanged': 'без изменений',
                'skipped': 'пропущен', 'error': 'ошибка'}


def print_result(res: FileResult, verbose: bool) -> None:
    icon = STATUS_ICON.get(res.status, '?')
    label = STATUS_LABEL.get(res.status, res.status)
    print(f'{icon} [{label}] {res.path}')
    show_tracks = verbose or res.status in ('changed', 'planned')
    if show_tracks:
        for row in res.tracks:
            print(f'      дорожка: {row}')
    for act in res.actions:
        print(f'      действие: {act}')
    for note in res.notes:
        print(f'      {note}')
    if res.error:
        print(f'      ОШИБКА: {res.error}')


def parse_exts(value: str) -> tuple[str, ...]:
    items = [('.' + e.strip().lower().lstrip('.')) for e in value.split(',') if e.strip()]
    return tuple(items) or VIDEO_EXTS


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog='subfix',
        description='Русификация субтитров: тег language=rus + default=1 на русской дорожке '
                    'и default=0 на остальных. Если субтитров в файле нет — вшивает внешние '
                    '.ass/.srt/.ssa из папки видео (и её подпапок).',
        epilog='Примеры:\n'
               '  py subfix.py "D:\\Torrents\\Shirobako (BDRip)" --recurse --dry-run\n'
               '  py subfix.py "D:\\Video\\movie.mkv"\n'
               '  py subfix.py "D:\\Torrents" --recurse --backup --report-json report.json',
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument('paths', nargs='+', help='видеофайлы и/или папки')
    p.add_argument('--recurse', action='store_true', help='обходить папки рекурсивно')
    p.add_argument('--ext', default=','.join(VIDEO_EXTS),
                   help='расширения видео через запятую (по умолчанию: %(default)s)')
    p.add_argument('--mode', choices=('both', 'tag', 'default'), default='both',
                   help='что менять: both — тег rus + default (по умолчанию); tag — только тег языка; '
                        'default — только флаг default')
    p.add_argument('--dry-run', action='store_true', help='только показать, что будет сделано')
    p.add_argument('--backup', action='store_true', help='создавать копию <файл>.bak перед изменением')
    p.add_argument('--subs-search', choices=('on', 'off'), default='on',
                   help='искать внешние субтитры, если встроенных нет (по умолчанию on)')
    p.add_argument('--subs-depth', type=int, default=3, metavar='N',
                   help='глубина поиска внешних субтитров в подпапках (по умолчанию %(default)s)')
    p.add_argument('--subs-variants', choices=('all', 'first', 'ask'), default='all',
                   help='если найдено несколько вариантов субтитров: all — вшить все дорожками '
                        '(по умолчанию), first — только первый, ask — спросить')
    p.add_argument('--embed-any-language', action='store_true',
                   help='вшивать внешние субтитры любого языка, а не только русские')
    p.add_argument('--fonts', choices=('auto', 'off'), default='auto',
                   help='пришивать шрифты из fonts/Fonts к MKV (по умолчанию auto)')
    p.add_argument('--mp4-ass-mode', choices=('to-mkv', 'mov_text'), default='to-mkv',
                   help='MP4 + внешние .ass: to-mkv — пересобрать в .mkv со стилями (по умолчанию); '
                        'mov_text — вшить в MP4 без стилей')
    p.add_argument('--force-track', type=int, metavar='N', default=None,
                   help='считать русской дорожку субтитров с 0-базовым номером N')
    p.add_argument('--single-is-russian', action=argparse.BooleanOptionalAction, default=True,
                   help='считать единственную дорожку субтитров русской, если признаков нет '
                        '(по умолчанию включено; отключается --no-single-is-russian)')
    p.add_argument('--verbose', action='store_true', help='подробный вывод (все дорожки каждого файла)')
    p.add_argument('--report-json', metavar='FILE', default=None, help='сохранить отчёт в JSON')
    p.add_argument('--ffmpeg', metavar='PATH', default=None, help='путь к ffmpeg')
    p.add_argument('--ffprobe', metavar='PATH', default=None, help='путь к ffprobe')
    p.add_argument('--mkvpropedit', metavar='PATH', default=None, help='путь к mkvpropedit')
    p.add_argument('--version', action='version', version='subfix 1.0')
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass
    ns = build_parser().parse_args(argv)
    opts = Options(
        recurse=ns.recurse,
        exts=parse_exts(ns.ext),
        mode=ns.mode,
        dry_run=ns.dry_run,
        backup=ns.backup,
        subs_search=ns.subs_search == 'on',
        subs_depth=max(0, ns.subs_depth),
        subs_variants=ns.subs_variants,
        embed_any_language=ns.embed_any_language,
        fonts=ns.fonts,
        mp4_ass_mode=ns.mp4_ass_mode,
        force_track=ns.force_track,
        single_is_russian=ns.single_is_russian,
        verbose=ns.verbose,
        report_json=ns.report_json,
    )
    tools = discover_tools(ns)
    if not tools.ffprobe or not tools.ffmpeg:
        print('Не найден ffmpeg/ffprobe. Установите: winget install Gyan.FFmpeg.Essentials -e',
              file=sys.stderr)
        return 2
    if ns.verbose:
        print(f'ffmpeg: {tools.ffmpeg}\nffprobe: {tools.ffprobe}\n'
              f'mkvpropedit: {tools.mkvpropedit or "НЕ НАЙДЕН"}')

    files, problems = collect_files(ns.paths, opts)
    for msg in problems:
        print(f'! {msg}')
    if not files:
        print('Видеофайлов не найдено.')
        return 0

    results: list[FileResult] = []
    for path in files:
        try:
            res = process_file(path, tools, opts)
        except KeyboardInterrupt:
            print('\nПрервано пользователем.')
            break
        except Exception as exc:  # noqa: BLE001 — один файл не должен ронять весь прогон
            res = FileResult(path=path, status='error', error=f'{type(exc).__name__}: {exc}')
        results.append(res)
        print_result(res, opts.verbose)

    counts = {k: sum(1 for r in results if r.status == k)
              for k in ('changed', 'planned', 'unchanged', 'skipped', 'error')}
    print('\n=== Итог ===')
    print(f'файлов: {len(results)}; изменено: {counts["changed"]}; '
          f'будет изменено (dry-run): {counts["planned"]}; без изменений: {counts["unchanged"]}; '
          f'пропущено: {counts["skipped"]}; ошибок: {counts["error"]}')
    if opts.report_json:
        report = {
            'dry_run': opts.dry_run,
            'mode': opts.mode,
            'summary': counts,
            'files': [
                {'path': str(r.path), 'status': r.status, 'tracks': r.tracks,
                 'actions': r.actions, 'notes': r.notes, 'error': r.error}
                for r in results
            ],
        }
        try:
            Path(opts.report_json).write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                              encoding='utf-8')
            print(f'Отчёт сохранён: {opts.report_json}')
        except OSError as exc:
            print(f'Не удалось сохранить отчёт: {exc}', file=sys.stderr)
    return 1 if counts['error'] else 0


if __name__ == '__main__':
    sys.exit(main())













