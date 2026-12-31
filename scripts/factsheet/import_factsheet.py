#!/usr/bin/env python3
"""KCC 팩트시트 PDF → 챗봇 자료(CSV) 갱신.

    python3 scripts/factsheet/import_factsheet.py 팩트시트.pdf [--report 보고서.md] [--check]

pdftotext(poppler)로 표를 읽어 합계를 검산한 뒤, 저장소의 CSV 3개를 갱신한다.
  1.사업부_부문정보 / 2.연결손익계산서 / 3.재무상태표
- 자료에 없는 분기·항목만 추가한다. 이미 있는 값은 고치지 않고, 팩트시트와 다르면 보고서에만 적는다.
  (예: 2025년 부문 실적은 중단영업을 뺀 비교용 수치로 정리돼 있어 팩트시트 값으로 덮으면 전년 비교가 틀어진다.)
- 표 모양이 바뀌었거나 검산이 맞지 않으면 아무 파일도 바꾸지 않고 오류로 끝난다.
표준 라이브러리만 사용한다. AI는 쓰지 않는다.
"""
import argparse, csv, io, re, statistics, subprocess, sys
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NUM = re.compile(r'\(?-?[\d,]+(?:\.\d+)?%?\)?')
SEGMENTS = ['실리콘', '건자재', '도료', '기타', '연결조정']
MONTH_END = {1: '03-31', 2: '06-30', 3: '09-30', 4: '12-31'}

# 팩트시트 항목명 → CSV 항목명 (공백 제거 후 비교)
IS_NAMES = {
    '법인세비용': '법인세비용(수익)', '총포괄손익(계산)': '총포괄손익',
    '지배기업소유주지분_순이익': '지배기업소유주지분(당기순이익)',
    '총포괄지배기업소유주지분': '지배기업소유주지분(총포괄손익)',
    '기본주당손익(원)': '기본주당손익', '희석주당손익(원)': '희석주당손익',
}
IS_ITEMS = ['매출액', '매출원가', '매출총이익', '판매비와관리비', '영업이익', '지분법손익', '금융수익', '금융원가',
            '순금융손익', '기타이익', '기타손실', '기타영업외손익', '법인세비용차감전순손익', '법인세비용', '당기순손익',
            '지배기업소유주지분_순이익', '기타포괄손익', '총포괄손익(계산)', '총포괄지배기업소유주지분',
            '기본주당손익(원)', '희석주당손익(원)']
IS_NEGATIVE = {'금융원가', '기타손실'}  # 기존 CSV가 음수로 적는 비용 항목
BS_NAMES = {
    '유동자산합계': '유동자산', '비유동자산합계': '비유동자산', '유동부채합계': '유동부채', '비유동부채합계': '비유동부채',
    '부채및자본총계': '부채 및 자본총계', '지분법적용투자지분': '지분법적용 투자지분',
}
BS_REQUIRED = ['유동자산합계', '비유동자산합계', '자산총계', '유동부채합계', '비유동부채합계', '부채총계', '자본총계', '부채및자본총계']


class ImportFailed(Exception):
    pass


def to_number(s):
    neg = s.startswith('(') or s.lstrip('(').startswith('-')
    body = re.sub(r'[(),%\-]', '', s)
    v = float(body) if '.' in body else int(body)
    return -v if neg else v


def parse_table(text, title):
    """제목이 title인 표 → (열 이름 목록, 별표가 붙은 열, {항목: {열: 값}}, 각주)"""
    parts = re.split(r'KCC Fact-sheet - ', text)
    body = next((p for p in parts if p.startswith(title)), None)
    if body is None:
        raise ImportFailed(f"'{title}' 표를 찾지 못했습니다. 팩트시트 양식이 바뀌었는지 확인해 주세요.")
    lines = body.split('\n')
    header = next((l for l in lines if l.strip().startswith('계정과목')), None)
    if header is None:
        raise ImportFailed(f"'{title}' 표에서 분기 제목 줄을 찾지 못했습니다.")
    raw = header.split()[1:]
    cols = [c.lstrip('*') for c in raw]
    if not cols or any(not re.fullmatch(r'[1-4]Q\d\d|FY20\d\d', c) for c in cols):
        raise ImportFailed(f"'{title}' 표의 분기 제목을 읽지 못했습니다: {raw}")
    starred = {c.lstrip('*') for c in raw if c.startswith('*')}
    rows = {}
    for line in lines[lines.index(header) + 1:]:
        m = re.match(r'\s*(\S+(?: \S+)*?)\s{2,}(.+)$', line)
        if not m:
            continue
        cells = m[2].split()
        if len(cells) != len(cols) or not all(NUM.fullmatch(c) for c in cells):
            continue
        name = re.sub(r'\s+', '', m[1])
        if name in rows:
            raise ImportFailed(f"'{title}' 표에 '{name}' 항목이 두 번 나옵니다.")
        rows[name] = dict(zip(cols, map(to_number, cells)))
    notes = [l.strip().lstrip('※').strip() for l in lines if l.strip().startswith('※')]
    return cols, starred, rows, ' '.join(notes)


def find_suspects(income):
    """지배기업 순이익 ÷ 주당손익(=주식 수)이 다른 분기와 1% 넘게 다르면 팩트시트 오기로 보고 넣지 않는다."""
    rows = income[2]
    name, eps = '지배기업소유주지분_순이익', rows['기본주당손익(원)']
    shares = {c: v / eps[c] for c, v in rows[name].items() if eps[c]}
    usual = statistics.median(shares.values())
    return {(name, c) for c, v in shares.items() if abs(v / usual - 1) > 0.01}


def verify(income, balance, segment, latest):
    """표 안의 합계가 맞는지 검산. 반올림 차이는 3백만원까지 허용."""
    errors, checked = [], 0

    def same(label, col, a, b):
        nonlocal checked
        checked += 1
        if abs(a - b) > 3:
            errors.append(f'{label} {col}: {a:,} ≠ {b:,}')

    for (cols, _, rows, _), need in ((income, IS_ITEMS), (balance, BS_REQUIRED),
                                     (segment, ['매출액계', '영업이익계'] + [f'영업이익_{s}' for s in SEGMENTS])):
        if latest not in cols:
            errors.append(f'표에 최신 분기({latest}) 열이 없습니다.')
        errors += [f"필수 항목 '{n}'을 읽지 못했습니다." for n in need if n not in rows]
    if errors:
        raise ImportFailed('\n'.join(errors))

    r = income[2]
    for c in income[0]:
        same('매출액-매출원가=매출총이익', c, r['매출액'][c] - r['매출원가'][c], r['매출총이익'][c])
        same('매출총이익-판관비=영업이익', c, r['매출총이익'][c] - r['판매비와관리비'][c], r['영업이익'][c])
        same('영업이익~기타손익 합계=세전이익', c, r['영업이익'][c] + r['지분법손익'][c] + r['금융수익'][c] - r['금융원가'][c]
             + r['기타이익'][c] - r['기타손실'][c], r['법인세비용차감전순손익'][c])
        same('당기순손익+기타포괄손익=총포괄손익', c, r['당기순손익'][c] + r['기타포괄손익'][c], r['총포괄손익(계산)'][c])
        if c not in income[1]:  # 별표(중단영업 분리) 분기는 순이익에 중단영업손익이 따로 더해진다
            same('세전이익-법인세=당기순손익', c, r['법인세비용차감전순손익'][c] - r['법인세비용'][c], r['당기순손익'][c])
    r = balance[2]
    for c in balance[0]:
        same('유동+비유동=자산총계', c, r['유동자산합계'][c] + r['비유동자산합계'][c], r['자산총계'][c])
        same('유동+비유동=부채총계', c, r['유동부채합계'][c] + r['비유동부채합계'][c], r['부채총계'][c])
        same('부채+자본=자산총계', c, r['부채총계'][c] + r['자본총계'][c], r['자산총계'][c])
    r = segment[2]
    for c in segment[0]:
        same('부문 매출 합계', c, sum(r[f'매출액_{s}'][c] for s in SEGMENTS[:-1]), r['매출액계'][c])
        same('부문 영업이익 합계', c, sum(r[f'영업이익_{s}'][c] for s in SEGMENTS), r['영업이익계'][c])
    for a, b in (('매출액', '매출액계'), ('영업이익', '영업이익계')):
        same(f'손익계산서와 부문표의 {a}', latest, income[2][a][latest], r[b][latest])
    if errors:
        raise ImportFailed('검산이 맞지 않습니다.\n' + '\n'.join(errors))
    return checked


def percent(part, whole):
    """소수 첫째 자리까지 사사오입"""
    v = Decimal(part) * 100 / Decimal(whole)
    return float(v.quantize(Decimal('0.1'), ROUND_HALF_UP))


def period(col):
    """'3Q26' → (2026, 3), 'FY2025' → (2025, None)"""
    return (int(col[2:]), None) if col.startswith('FY') else (2000 + int(col[2:]), int(col[0]))


class Sheet:
    """CSV 한 개. 기존 값은 그대로 두고 새 줄만 끼워 넣는다."""

    def __init__(self, prefix):
        found = sorted(ROOT.glob(f'{prefix}*.csv'))
        if len(found) != 1:
            raise ImportFailed(f"'{prefix}'로 시작하는 CSV가 1개여야 하는데 {len(found)}개입니다.")
        self.path = found[0]
        # 줄바꿈이 섞이면 챗봇이 여러 행을 한 행으로 잘못 읽으므로 \n으로 통일한다. BOM은 그대로 둔다.
        self.text = self.path.read_bytes().decode('utf-8').replace('\r\n', '\n')
        reader = csv.DictReader(io.StringIO(self.text.lstrip('\ufeff'), newline=''))
        self.fields = reader.fieldnames
        self.rows = list(reader)
        self.added, self.differs, self.matched, self.edited = [], [], 0, False

    def to_csv(self, rows):
        out = io.StringIO()
        csv.DictWriter(out, self.fields, lineterminator='\n').writerows(rows)
        return out.getvalue()

    def save(self, latest):
        if not self.added and not self.edited:
            return
        # 챗봇은 앞쪽 행을 먼저 찾으므로 최신 분기를 제목 줄 바로 아래에 끼워 넣는다. 기존 줄은 건드리지 않는다.
        header, rest = self.text.split('\n', 1)
        new = self.to_csv(sorted(self.added, key=lambda r: r['기준일'], reverse=True))
        self.path.write_bytes((header + '\n' + new + rest).encode('utf-8'))
        if not latest:
            return
        name = re.sub(r"-(?:\dQ\d\d|'?\d\d년?)\)", f'-{latest})', self.path.name)
        if name != self.path.name:
            self.path = self.path.rename(self.path.with_name(name))

    def apply(self, same_period, base_name, new_name, value, make, tolerance=1.0, siblings=()):
        """없으면 추가하고, 있으면 비교만 한다. (1백만원 차이는 반올림으로 본다)
        siblings: 기존 CSV에서 같은 이름을 쓰는 다른 항목의 값 (예: 유동/비유동 '기타부채')"""
        hits = [r for r in self.rows if same_period(r) and self.item(r) in {base_name, new_name}]
        if not hits:
            self.added.append(make(value))
        for row in hits:
            if any(abs(float(row['수치']) - v) <= tolerance for v in (value, *siblings)):
                self.matched += 1
            else:
                line = (row['기간표준'], self.label(row), row['수치'], ' 또는 '.join(map(str, dict.fromkeys((value, *siblings)))))
                if not any(d[:3] == line[:3] for d in self.differs):
                    self.differs.append(line)

    def item(self, r):
        return r['항목']

    def label(self, r):
        return r['항목']


class SegmentSheet(Sheet):
    def newest(self):
        y, q = max((r['연도'], r['분기']) for r in self.rows if r['분기'].startswith('Q'))
        return int(y), int(q[1:])

    def upsert(self, new):
        """사람이 올린 값: 있으면 고치고 없으면 추가한다. 이전 값을 돌려준다."""
        for n, r in enumerate(self.rows):
            if r['기준일'] == new['기준일'] and r['분기'] == new['분기'] and self.item(r) == self.item(new):
                old = r['수치']
                if float(old) == float(new['수치']):
                    return new['수치']
                lines = self.text.split('\n')
                lines[n + 1] = self.to_csv([new]).rstrip('\n')
                self.text, self.rows[n], self.edited = '\n'.join(lines), new, True
                return old
        self.added.append(new)
        return None

    def item(self, r):
        return (r['사업부'], r['상세항목'])

    def label(self, r):
        return f"{r['사업부']} {r['상세항목']}"


def synonyms(sheet, match, drop):
    """같은 항목의 기존 행에서 검색용 동의어를 가져온다 (분기·날짜가 든 조각은 제외)"""
    row = next((r for r in sheet.rows if match(r)), None)
    if row is None:
        return []
    parts = [p.strip() for p in row['search_text'].split(' | ')]
    return [p for p in parts if p and p not in drop and not re.search(r'20\d\d|기준 |누적|누계|순분기|연도말|잠정', p)]


def update_statement(sheet, table, items, names, is_income, skip=frozenset()):
    cols, starred, rows, note = table
    kind = '연결손익계산서' if is_income else '연결재무상태표'
    group = '연결손익계산서' if is_income else '재무상태표'
    for col in cols:
        y, q = period(col)
        date = f'{y}-{MONTH_END[q or 4]}'
        if is_income:
            code = f'{q}분기(순분기)' if q else '연도말'
            std = f'{y}년 {q}분기(순분기)' if q else f'{y}년말'
            when = [std, f'{y}년 {q}Q 순분기' if q else f'{y}년 누적']
            spoken, tag = std, (f'{y}년{q}분기_순분기' if q else std)
        else:
            if not q:
                continue
            code, std = f'Q{q}', f'{y} Q{q}'
            when = [std, f'{y}년 Q{q}', f'{y}년 {q}분기']
            spoken, tag = f'{y}년 {q}분기', f'{y}Q{q}'
        for src in items:
            if src not in rows or (src, col) in skip:
                continue
            value = rows[src][col]
            if is_income and src in IS_NEGATIVE:
                value = -value
            new = names.get(src, src)
            base = re.sub(r'\((?:당기순이익|총포괄손익|비유동)\)$', '', new)
            twins = [rows[o][col] for o in items if o != src and o in rows and (o, col) not in skip
                     and re.sub(r'\((?:당기순이익|총포괄손익|비유동)\)$', '', names.get(o, o)) == base]
            unit = '원' if '주당손익' in new else '백만원'

            def make(v, new=new, base=base, unit=unit):
                extra = synonyms(sheet, lambda r: r['항목'] == base, {new, unit, kind, group})
                star = f' ({note})' if col in starred and note else ''
                return {
                    '기준일': date, '연도': str(y), '분기': code, '기간표준': std, '데이터구분': group, '구분': kind,
                    '항목': new, '수치': str(v), '단위': unit, 'search_tag': f'{tag}|{group}|{new}|{unit}',
                    'search_text': ' | '.join([*when, f'{date} 기준 {new}', group, kind, new, *dict.fromkeys(extra), unit]),
                    'fact_text': f'{spoken} {kind} 기준 {new}은(는) {v}{unit}이며 기준일은 {date}입니다. 출처: KCC 팩트시트{star}',
                }

            sheet.apply(lambda r: r['기준일'] == date and r['분기'] == code, base, new, value, make, siblings=twins)


def segment_row(sheet, y, q, seg, account, item, v, source):
    date, code = f'{y}-{MONTH_END[q or 4]}', f'Q{q}' if q else 'YTD'
    spoken = f'{y}년 {q}분기' if q else f'{y}년 연간'
    unit = '%' if item.endswith('(%)') else '백만원'
    extra = synonyms(sheet, lambda r: r['사업부'] == seg and r['상세항목'] == item, {'사업부', '부문정보', seg, item, unit})
    return {
        '기준일': date, '연도': str(y), '분기': code, '기간표준': f'{y} {code}', '사업부': seg, '재무계정': account,
        '상세항목': item, '수치': str(v), '단위': unit, 'search_tag': f'{y}{code}|{seg}|{account}|{item}|{unit}',
        'search_text': ' | '.join([f'{y} {code}', f'{y}년 {code}', spoken, f'{date} 기준 {seg} {item}', '사업부', '부문정보',
                                   seg, item, *dict.fromkeys(extra), unit]),
        'fact_text': f"{spoken} 사업부 부문정보 기준 {seg}의 {item.replace('(%)', '')}은 {v}{unit}이며 기준일은 {date}입니다. 출처: {source}",
        '수치표시': str(v),
    }


def update_segments(sheet, table, income):
    cols, starred, rows, note = table
    for col in cols:
        y, q = period(col)
        date = f'{y}-{MONTH_END[q or 4]}'
        code = f'Q{q}' if q else 'YTD'
        facts = []
        for seg in ['전사(공통)', *SEGMENTS]:
            whole = seg == '전사(공통)'
            if seg != '연결조정':
                facts.append((seg, '매출액', '매출액', rows['매출액계' if whole else f'매출액_{seg}'][col]))
            facts.append((seg, '영업이익', '영업이익', rows['영업이익계' if whole else f'영업이익_{seg}'][col]))
            if seg != '연결조정':
                facts.append((seg, '영업이익', '영업이익률(%)', rows['영업이익률_전사' if whole else f'영업이익률_{seg}'][col]))
        if col in income[0] and y >= 2026:  # 당기순이익은 기존 자료도 2026년부터 전사 기준으로만 있다
            net = income[2]['당기순손익'][col]
            facts.append(('전사(공통)', '당기순이익', '당기순이익', net))
            facts.append(('전사(공통)', '당기순이익', '당기순이익률(%)', percent(net, rows['매출액계'][col])))
        for seg, account, item, value in facts:
            unit = '%' if item.endswith('(%)') else '백만원'

            def make(v, seg=seg, account=account, item=item):
                star = f' ({note})' if col in starred and note else ''
                if account == '당기순이익' and star:
                    star = ' (당기순이익은 중단영업손익을 포함한 값)'
                return segment_row(sheet, y, q, seg, account, item, v, f'KCC 팩트시트{star}')

            sheet.apply(lambda r: r['기준일'] == date and r['분기'] == code, (seg, item), (seg, item), value, make,
                        tolerance=0.06 if unit == '%' else 1.0)


def report(latest, checked, sheets, income, suspects):
    out = [f'## {latest} 팩트시트 반영 결과', '', f'표 안의 합계 {checked}건을 검산했고 모두 맞습니다.', '',
           '| 자료 | 새로 추가 | 기존 값과 일치 | 기존 값과 다름 (고치지 않음) |', '|---|---|---|---|']
    out += [f'| {s.path.name} | {len(s.added)} | {s.matched} | {len(s.differs)} |' for s in sheets]
    new = [r for r in sheets[0].added if r['분기'] != 'YTD' and r['단위'] == '백만원' and r['사업부'] == '전사(공통)']
    if new:
        out += ['', '### 새로 들어간 전사 실적', '', '| 기간 | 항목 | 값 (백만원) |', '|---|---|---|']
        out += [f"| {r['기간표준']} | {r['상세항목']} | {int(r['수치']):,} |" for r in new]
    if suspects:
        out += ['', '### 팩트시트 오기로 보여 넣지 않은 값', '',
                '주당손익으로 역산한 순이익과 크게 다릅니다. 팩트시트 원본을 확인해 주세요.', '', '| 기간 | 항목 | 팩트시트 |', '|---|---|---|']
        out += [f'| {c} | {n} | {income[2][n][c]:,} |' for n, c in sorted(suspects)]
    lines = [f'| {p} | {n} | {a} | {b} |' for s in sheets for p, n, a, b in s.differs]
    if lines:
        out += ['', '### 기존 값과 팩트시트가 다른 곳', '', '기존 값을 그대로 두었습니다. 기준(중단영업 제외 등)이 달라서일 수도 있고 기존 값의 오기일 수도 있습니다.',
                '', '| 기간 | 항목 | 챗봇 자료 | 팩트시트 |', '|---|---|---|---|', *lines]
    return '\n'.join(out) + '\n'


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('pdf')
    ap.add_argument('--report', help='결과를 적을 마크다운 파일')
    ap.add_argument('--check', action='store_true', help='파일을 바꾸지 않고 결과만 출력')
    a = ap.parse_args()
    text = subprocess.run(['pdftotext', '-layout', a.pdf, '-'], capture_output=True, check=True).stdout.decode('utf-8')
    m = re.search(r'([1-4])Q\s*(20\d\d)\s*KCC Fact-sheet', text)
    if not m:
        raise ImportFailed("첫 장에서 'nQ 20yy KCC Fact-sheet' 제목을 찾지 못했습니다. 팩트시트가 맞는지 확인해 주세요.")
    latest = f'{m[1]}Q{m[2][2:]}'
    income = parse_table(text, '연결손익계산서')
    balance = parse_table(text, '연결재무상태표')
    segment = parse_table(text, '사업부문별 실적')
    checked = verify(income, balance, segment, latest)
    suspects = find_suspects(income)

    seg, inc, bal = SegmentSheet('1.사업부_부문정보'), Sheet('2.연결손익계산서'), Sheet('3.재무상태표')
    update_segments(seg, segment, income)
    update_statement(inc, income, IS_ITEMS, IS_NAMES, True, suspects)
    update_statement(bal, balance, [n for n in balance[2] if n != '비지배지분'], BS_NAMES, False)
    sheets = [seg, inc, bal]
    if not a.check:
        for s in sheets:
            s.save(latest)
    text = report(latest, checked, sheets, income, suspects)
    if a.report:
        Path(a.report).write_text(text, encoding='utf-8')
    print(text)


if __name__ == '__main__':
    try:
        main()
    except ImportFailed as e:
        sys.exit(f'팩트시트를 반영하지 못했습니다.\n{e}')
