/**
 * 모든 질문에 항상 붙이는 핵심 재무지표 표.
 *
 * searchContext 는 질문에 재무 낱말이 있을 때만 지표 행을 고르므로, "전쟁이 나면 어떤 영향이 있나" 같은
 * 질문에서는 부채비율이 빠져 챗봇이 "데이터에 없다"고 답했다. 그래서 검색과 상관없이 표를 먼저 넣는다.
 * 숫자는 DART 수집분과 저장소 CSV에서 매번 계산하므로, 새 분기 자료가 들어오면 따로 고치지 않아도 바뀐다.
 */
type DataFile = { name: string; data: any[][] };
type Column = Record<string, number>;

const num = (v: unknown): number | null => {
  const s = String(v ?? '').replace(/,/g, '').trim();
  return s !== '' && Number.isFinite(Number(s)) ? Number(s) : null;
};

/** 제목 줄 이름으로 읽는다. 파일이 없거나 제목이 바뀌었으면 빈 목록 */
function records(files: DataFile[], match: (name: string) => boolean): Record<string, string>[] {
  const file = files.find((f) => match(f.name));
  if (!file?.data?.length) return [];
  const head = file.data[0].map((h) => String(h ?? '').replace(/^\uFEFF/, '').trim());
  return file.data.slice(1).map((r) => Object.fromEntries(head.map((h, i) => [h, String(r[i] ?? '').trim()])));
}

/** 기간(열)마다 { 항목: 수치 } 로 모은다. 같은 항목이 겹치면 먼저 나온 값을 쓴다. */
function collect(rows: Record<string, string>[], key: (r: Record<string, string>) => string, item: (r: Record<string, string>) => string) {
  const out: Record<string, Column> = {};
  for (const r of rows) {
    const k = key(r), name = item(r), v = num(r['수치']);
    if (!k || !name || v === null) continue;
    out[k] ??= {};
    out[k][name] ??= v;
  }
  return out;
}

const BORROWINGS = ['단기차입금', '유동성장기차입금', '유동성사채', '장기차입금', '비유동사채'];
const ratio = (a?: number, b?: number) => (a !== undefined && b ? (a / b) * 100 : undefined);
const won = (v?: number) => (v === undefined ? '-' : Math.round(v).toLocaleString('en-US'));
const pct = (v?: number) => (v === undefined ? '-' : `${v.toFixed(1)}%`);
const times = (v?: number) => (v === undefined ? '-' : `${v.toFixed(1)}배`);

const cache = new WeakMap<object, string>();

export function keyMetrics(files: DataFile[]): string {
  const hit = cache.get(files);
  if (hit !== undefined) return hit;
  let text = '';
  try { text = build(files); } catch (e) { console.warn('핵심 재무지표 표를 만들지 못했습니다:', e); }
  cache.set(files, text);
  return text;
}

function build(files: DataFile[]): string {
  const consolidated = (r: Record<string, string>) => r['재무제표종류'] === '연결재무제표';
  const dartYear = collect(records(files, (n) => n.startsWith('DART_주요재무계정')).filter(consolidated), (r) => r['연도'], (r) => r['항목']);
  const ratios = collect(records(files, (n) => n.startsWith('4.')), (r) => r['연도'], (r) => r['지표']);
  const credit = collect(records(files, (n) => n.startsWith('5.')), (r) => r['연도'], (r) => r['지표']);
  const sheet = collect(records(files, (n) => n.startsWith('3.')), (r) => `${r['연도']}${r['분기']}`, (r) => r['항목']);
  const total = collect(records(files, (n) => n.startsWith('1.')).filter((r) => r['사업부'] === '전사(공통)'), (r) => `${r['연도']}${r['분기']}`, (r) => r['상세항목']);
  // 1번 파일의 분기 순이익은 중단영업 제외 값이 섞여 있어, 공시 순이익과 합이 맞는 연결손익계산서를 쓴다
  const income = collect(records(files, (n) => n.startsWith('2.')).filter((r) => /^[1-4]분기\(순분기\)$/.test(r['분기'])), (r) => `${r['연도']}Q${r['분기'][0]}`, (r) => r['항목']);
  const quarterRows = records(files, (n) => /^DART_\d{4}년_최신분기/.test(n)).filter(consolidated);
  const dartQuarter = collect(quarterRows, (r) => {
    const q = r['보고서'].startsWith('1분기') ? 'Q1' : r['보고서'].startsWith('반기') ? 'Q2' : 'Q3';
    return `${r['연도']}${q}`;
  }, (r) => r['항목']);

  // 재무상태: 최근 3개 연도말 + 그 뒤의 분기말
  const years = [...new Set([...Object.keys(dartYear), ...Object.keys(ratios)])].sort().slice(-3);
  const lastYear = years[years.length - 1] || '0';
  const after = [...new Set([...Object.keys(sheet), ...Object.keys(dartQuarter)])].filter((k) => /^\d{4}Q[1-3]$/.test(k) && k.slice(0, 4) > lastYear).sort().slice(-3);
  const columns = [...years.map((y) => ({ label: `${y}년말`, key: `${y}Q4`, year: y })), ...after.map((k) => ({ label: `${k.slice(0, 4)}년 ${k[5]}분기말`, key: k, year: '' }))];
  if (!columns.length) return '';

  const balance = columns.map(({ key, year }) => {
    const s = sheet[key] || {}, d = (year ? dartYear[year] : dartQuarter[key]) || {}, r = ratios[year] || {}, c = credit[year] || {};
    // 지난 연도 비교 수치는 나중에 다시 작성되므로, 연도말은 가장 최근 사업보고서(DART)를 먼저 쓴다
    const get = (name: string, alias = name) => d[name] ?? r[alias] ?? s[name];
    const assets = get('자산총계'), liabilities = get('부채총계'), equity = get('자본총계', '자기자본');
    const debt = BORROWINGS.some((b) => s[b] !== undefined) ? BORROWINGS.reduce((sum, b) => sum + (s[b] ?? 0), 0) : r['차입금'];
    const cash = s['현금및현금성자산'] === undefined ? undefined : s['현금및현금성자산'] + (s['단기금융상품'] ?? 0);
    return {
      '부채비율 (부채총계/자본총계)': pct(ratio(liabilities, equity)),
      '자기자본비율 (자본총계/자산총계)': pct(ratio(equity, assets)),
      '유동비율 (유동자산/유동부채)': pct(ratio(get('유동자산'), get('유동부채'))),
      '차입금의존도 (차입금/자산총계)': pct(ratio(debt, assets)),
      '차입금 (리스부채 제외)': won(debt),
      '순차입금 (리스부채 제외)': won(debt !== undefined && cash !== undefined ? debt - cash : undefined),
      '순차입금 (리스부채 포함)': won(c['순차입금']),
      '자산총계': won(assets),
      '부채총계': won(liabilities),
      '자본총계': won(equity),
      'ROE (당기순이익/자기자본)': pct(r['자기자본순이익률(roe)']),
      'EBITDA': won(c['EBITDA']),
      'EBITDA/이자비용': times(c['EBITDA'] !== undefined && c['이자비용'] ? c['EBITDA'] / Math.abs(c['이자비용']) : undefined),
    } as Record<string, string>;
  });

  // 실적: 최근 3개 연도 + 최근 5개 분기(전년 같은 분기와 비교할 수 있게)
  const quarters = Object.keys(total).filter((k) => /^\d{4}Q[1-4]$/.test(k) && total[k]['매출액'] !== undefined).sort().slice(-5);
  const find = (c: Column, names: string[]) => names.map((n) => c[n]).find((v) => v !== undefined);
  const results = [
    ...years.filter((y) => dartYear[y]).map((y) => ({ label: `${y}년`, c: dartYear[y] })),
    ...quarters.map((k) => ({ label: `${k.slice(0, 4)}년 ${k[5]}분기`, c: { ...total[k], '당기순이익': income[k]?.['당기순손익'] ?? total[k]['당기순이익'] } })),
  ].map(({ label, c }) => {
    const sales = find(c, ['매출액', '영업수익', '수익(매출액)']), op = find(c, ['영업이익', '영업이익(손실)']);
    return { label, values: { '매출액': won(sales), '영업이익': won(op), '영업이익률': pct(ratio(op, sales)), '당기순이익': won(find(c, ['당기순이익', '당기순이익(손실)'])) } as Record<string, string> };
  });

  const table = (labels: string[], cols: Record<string, string>[]) => {
    const names = Object.keys(cols[0]).filter((n) => cols.some((c) => c[n] !== '-'));
    return [`| 구분 | ${labels.join(' | ')} |`, `|${'---|'.repeat(labels.length + 1)}`, ...names.map((n) => `| ${n} | ${cols.map((c) => c[n]).join(' | ')} |`)].join('\n');
  };
  return [
    '### KCC 핵심 재무지표 (모든 질문에 항상 제공) ###',
    '연결 기준, 금액 단위는 백만원. DART 공시와 KCC IR 자료로 계산했다. 재무 상태나 위험을 다루는 답변에는 이 표의 최신 분기 값을 기준 시점과 함께 쓴다. 표에 있는 지표를 "데이터에 없다"거나 "확인이 어렵다"고 쓰지 않는다. "-"는 해당 시점에 집계하지 않은 값이다. 재무와 관계없는 질문이면 이 표를 언급하지 않는다.',
    table(columns.map((c) => c.label), balance),
    ...(results.length ? ['분기 매출과 영업이익은 중단영업을 제외한 비교용 기준이라 2025년 분기 합계가 연간 공시 수치와 조금 다르다. 당기순이익은 중단영업을 포함한 공시 기준이다.', table(results.map((r) => r.label), results.map((r) => r.values))] : []),
  ].join('\n\n');
}
