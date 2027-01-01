#!/usr/bin/env python3
"""upload 폴더에 올린 엑셀·CSV를 챗봇 자료에 반영한다. (팩트시트 PDF는 import_factsheet.py가 처리)

    python3 scripts/factsheet/import_upload.py upload/부문정보.xlsx [--report 보고서.md]

1) 부문정보 양식(분기·사업부·매출액·영업이익): 1번 자료에 추가하거나, 이미 있는 값이면 올린 값으로 고친다.
2) 챗봇 자료와 제목 줄이 같은 파일(파일명이 '1.' '4.' '★6.' 등으로 시작): 그 자료를 통째로 바꾼다.
CSV의 한글 인코딩(CP949)과 줄바꿈은 챗봇이 읽을 수 있게 자동으로 고친다.
"""
import argparse, csv, io, re, sys
from pathlib import Path

from import_factsheet import ROOT, SEGMENTS, ImportFailed, SegmentSheet, percent, segment_row

FORM = ['분기', '사업부', '매출액', '영업이익']
ALIASES = {'전사': '전사(공통)', '합계': '전사(공통)', '계': '전사(공통)'}


def read_table(path):
    """엑셀·CSV → 문자열 표 (빈 줄 제외)"""
    if path.suffix.lower() == '.xlsx':
        import openpyxl
        ws = openpyxl.load_workbook(path, read_only=True, data_only=True).worksheets[0]
        rows = [[cell_text(c) for c in r] for r in ws.iter_rows(values_only=True)]
    else:
        raw = path.read_bytes()
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = raw.decode('cp949')
        text = text.replace('\r\n', '\n').replace('\r', '\n')
        rows = list(csv.reader(io.StringIO(text), delimiter='\t' if '\t' in text.split('\n', 1)[0] else ','))
        rows = [[c.strip() for c in r] for r in rows]
    rows = [r for r in rows if any(r)]
    if not rows:
        raise ImportFailed(f'{path.name}: 내용이 없습니다.')
    return rows


def cell_text(v):
    if v is None:
        return ''
    if hasattr(v, 'strftime'):
        return v.strftime('%Y-%m-%d')
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(round(v, 6))
    return str(v).strip()


def amount(text, where):
    t = text.replace(',', '').replace('△', '-').replace('▲', '-').replace(' ', '')
    if re.fullmatch(r'\(.+\)', t):
        t = '-' + t[1:-1]
    try:
        return round(float(t))
    except ValueError:
        raise ImportFailed(f"{where}: '{text}'은 숫자가 아닙니다.")


def parse_period(text, where):
    m = re.fullmatch(r'([1-4])\s*Q\s*(?:20)?(\d\d)', text, re.I)
    if m:
        return 2000 + int(m[2]), int(m[1])
    m = re.fullmatch(r'(20\d\d)\s*년?\s*([1-4])\s*분기', text)
    if m:
        return int(m[1]), int(m[2])
    m = re.fullmatch(r'(?:FY\s*)?(20\d\d)\s*(?:년|년 연간|연간)?', text, re.I)
    if m:
        return int(m[1]), None
    raise ImportFailed(f"{where}: 분기 '{text}'을 읽지 못했습니다. 4Q26 또는 FY2026처럼 적어 주세요.")


def import_form(path, rows):
    """양식 → 1번 자료. 합계가 부문의 합과 맞는지 확인한다."""
    index = [rows[0].index(h) for h in FORM]
    data = {}
    for n, row in enumerate(rows[1:], 2):
        row += [''] * (len(rows[0]) - len(row))
        when, seg, sales, profit = (row[i] for i in index)
        if not sales and not profit:
            continue
        where = f'{path.name} {n}번째 줄'
        seg = ALIASES.get(seg, seg)
        if seg not in ['전사(공통)', *SEGMENTS]:
            raise ImportFailed(f"{where}: 사업부 '{seg}'은 없는 이름입니다. ({', '.join(['전사', *SEGMENTS])} 중 하나)")
        key = parse_period(when, where)
        if seg in data.setdefault(key, {}):
            raise ImportFailed(f'{where}: {when} {seg}이 두 번 나옵니다.')
        data[key][seg] = {'매출액': amount(sales, where) if sales else None, '영업이익': amount(profit, where) if profit else None}
    if not data:
        raise ImportFailed(f'{path.name}: 입력된 숫자가 없습니다.')

    problems = []
    for (y, q), segs in data.items():
        whole = segs.get('전사(공통)')
        for item, parts in (('매출액', SEGMENTS[:-1]), ('영업이익', SEGMENTS)):
            values = [segs.get(s, {}).get(item) for s in parts]
            if whole and whole[item] is not None and None not in values and abs(sum(values) - whole[item]) > 5:
                problems.append(f'{y}년 {q or "연간"}{"분기" if q else ""} {item}: 부문 합 {sum(values):,} ≠ 전사 {whole[item]:,}')
    if problems:
        raise ImportFailed('부문 합계가 전사 값과 맞지 않습니다.\n' + '\n'.join(problems))

    sheet = SegmentSheet('1.사업부_부문정보')
    lines = []
    for (y, q), segs in data.items():
        for seg, v in segs.items():
            facts = [(n, n, v[n]) for n in ('매출액', '영업이익') if v[n] is not None and not (seg == '연결조정' and n == '매출액')]
            if seg != '연결조정' and v['매출액'] and v['영업이익'] is not None:
                facts.append(('영업이익', '영업이익률(%)', percent(v['영업이익'], v['매출액'])))
            for account, item, value in facts:
                new = segment_row(sheet, y, q, seg, account, item, value, 'KCC IR 부문정보')
                old = sheet.upsert(new)
                if old != new['수치']:
                    lines.append(f"| {new['기간표준']} | {seg} {item} | {old or '(없음)'} | {value} |")
    newest = max(((y, q) for y, q in data if q), default=None)
    sheet.save(f'{newest[1]}Q{newest[0] % 100}' if newest and newest > sheet.newest() else None)
    return ['## 부문정보 반영 결과', '', f'올린 파일: {path.name}', '', *(
        ['| 기간 | 항목 | 이전 | 새 값 |', '|---|---|---|---|', *lines] if lines else ['기존 자료와 모두 같아 바뀐 값이 없습니다.'])]


def import_whole(path, rows):
    """챗봇 자료 한 개를 통째로 교체"""
    prefix = re.match(r'★?\d+\.', path.name)
    found = [p for p in ROOT.glob('*.csv') if prefix and p.name.startswith(prefix[0])]
    if len(found) != 1:
        raise ImportFailed(f"{path.name}: 부문정보 양식이 아니고, 바꿀 자료도 찾지 못했습니다. "
                           f"제목 줄을 {', '.join(FORM)}로 하거나 파일명을 챗봇 자료처럼 '1.'로 시작해 주세요.")
    old = read_table(found[0])
    if [h for h in rows[0] if h] != old[0]:
        raise ImportFailed(f"{path.name}: 제목 줄이 기존 자료와 다릅니다.\n기존: {', '.join(old[0])}\n올린 파일: {', '.join(rows[0])}")
    width = len(old[0])
    bad = [n for n, r in enumerate(rows, 1) if len(r) < width or any(r[width:])]
    if bad:
        raise ImportFailed(f'{path.name}: {bad[0]}번째 줄의 칸 수가 제목 줄과 다릅니다.')
    out = io.StringIO()
    csv.writer(out, lineterminator='\n').writerows(r[:width] for r in rows)
    found[0].unlink()
    target = ROOT / f'{path.stem}.csv'
    target.write_bytes(b'\xef\xbb\xbf' + out.getvalue().encode('utf-8'))
    return ['## 자료 교체 결과', '', f'{found[0].name} → {target.name}', '', f'{len(old) - 1:,}행 → {len(rows) - 1:,}행',
            *(['', '**행이 줄었습니다. 빠진 자료가 없는지 확인해 주세요.**'] if len(rows) < len(old) else [])]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('file', type=Path)
    ap.add_argument('--report', type=Path)
    a = ap.parse_args()
    if a.file.suffix.lower() not in ('.xlsx', '.csv'):
        raise ImportFailed(f'{a.file.name}: PDF, xlsx, csv 파일만 쓸 수 있습니다.')
    rows = read_table(a.file)
    text = '\n'.join((import_form if set(FORM) <= set(rows[0]) and '기준일' not in rows[0] else import_whole)(a.file, rows)) + '\n'
    if a.report:
        a.report.write_text(text, encoding='utf-8')
    print(text)


if __name__ == '__main__':
    try:
        main()
    except ImportFailed as e:
        sys.exit(f'파일을 반영하지 못했습니다.\n{e}')
