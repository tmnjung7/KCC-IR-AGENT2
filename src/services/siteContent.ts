/**
 * 홈페이지(kccir.co.kr)에 공개된 자료를 답변 근거로 쓰기 위한 검색.
 *
 * 자료는 .github/workflows/site-content.yml 이 매시간 홈페이지에서 읽어 ir-data 브랜치에 저장한다.
 * 기존 searchContext 는 재무지표 행을 항상 우선하므로, 질문의 낱말에 잘 맞는 표의 행과 문서 조각을
 * 따로 골라 앞에 붙인다. 전체 길이는 그대로(40,000자)라 답변 비용이 늘지 않는다.
 */
import { keyMetrics } from './keyMetrics';

export interface SiteDoc { kind: string; title: string; date: string; url: string; lang: string; chunks: { page: number; text: string }[] }
export interface SiteContent {
  docs: SiteDoc[];
  texts: { title: string; date: string; url: string; lang: string; text: string }[];
}
type DataFile = { name: string; data: any[][] };

const SITE_CONTENT_URL = 'https://raw.githubusercontent.com/tmnjung7/KCC-IR-AGENT2/ir-data/site-content.json';
const MAX_CONTEXT = 40000;
const MAX_ROWS = 4000;
const MAX_CHUNKS = 8000;

/** 못 읽어도 기존 자료만으로 답할 수 있으므로 오류를 내지 않는다. */
export async function fetchSiteContent(): Promise<SiteContent | null> {
  try {
    const res = await fetch(SITE_CONTENT_URL, { signal: AbortSignal.timeout(20000) });
    if (!res.ok) return null;
    const json = await res.json();
    return Array.isArray(json?.docs) && Array.isArray(json?.texts) ? json : null;
  } catch {
    return null;
  }
}

const PARTICLE = /(에서는|에서|으로|부터|까지|에게|이나|은|는|이|가|을|를|의|에|와|과|도|만|로)$/;
const STOP = /^(알려줘|알려주세요|알려|무엇|뭐야|뭐|어때|어떻게|얼마|얼마야|언제|누구|누구야|어디|어디서|있어|있나요|대한|대해|관련|설명|설명해줘|보여줘|해줘|궁금|kcc|케이씨씨|the|what|was|were|is|are|of|in|for|and|to|how|who|when|does|did|its|s)$/;

/** 한글은 두 글자씩, 영문·숫자는 낱말 그대로 나눈다. '3분기', '3Q26', 'Q3' 는 같은 낱말로 본다. */
function tokens(text: string, isQuery = false): string[] {
  const words = text.toLowerCase().replace(/(\d),(?=\d{3})/g, '$1')
    .replace(/([1-4])\s*분기/g, ' q$1 ')
    .replace(/([1-4])q\s?(\d{2})(?!\d)/g, ' q$1 20$2 ')
    .replace(/([1-4])q/g, ' q$1 ')
    .replace(/(20\d{2})년/g, ' $1 ')
    .match(/[가-힣]+|[a-z0-9]+/g) || [];
  const out: string[] = [];
  for (let w of words) {
    if (isQuery) {
      if (STOP.test(w)) continue;
      if (/^[가-힣]{3,}$/.test(w)) w = w.replace(PARTICLE, '');
    }
    if (!/^[가-힣]/.test(w)) out.push(w);
    else if (w.length === 1) { if (!isQuery) out.push(w); }
    else for (let i = 0; i < w.length - 1; i++) out.push(w.slice(i, i + 2));
  }
  return out;
}

interface Entry { line: string; tf: Map<string, number>; len: number; boost: number; doc?: SiteDoc }

function entry(line: string, searchable: string, boost = 1, doc?: SiteDoc): Entry {
  const list = tokens(searchable);
  const tf = new Map<string, number>();
  for (const t of list) tf.set(t, (tf.get(t) || 0) + 1);
  return { line, tf, len: list.length, boost, doc };
}

/** 낱말이 드물수록, 질문의 낱말을 많이 담을수록 높은 점수 (BM25) */
function rank(entries: Entry[], query: string[]): { e: Entry; score: number }[] {
  const avg = entries.reduce((s, e) => s + e.len, 0) / (entries.length || 1);
  const idf = new Map(query.map((t) => {
    const df = entries.reduce((n, e) => n + (e.tf.has(t) ? 1 : 0), 0);
    return [t, Math.log(1 + (entries.length - df + 0.5) / (df + 0.5))];
  }));
  return entries.map((e) => {
    let score = 0;
    for (const t of idf.keys()) {
      const f = e.tf.get(t);
      if (f) score += idf.get(t)! * (f * 2.2) / (f + 1.2 * (0.5 + 0.5 * e.len / avg));
    }
    return { e, score: score * e.boost };
  }).filter((r) => r.score > 0).sort((a, b) => b.score - a.score);
}

const rowCache = new WeakMap<object, Entry[]>();
const siteCache = new WeakMap<object, Record<string, Entry[]>>();

function rowEntries(files: DataFile[]): Entry[] {
  return files.flatMap((f) => {
    let list = rowCache.get(f);
    if (!list) {
      const head = f.data[0] || [];
      list = f.data.slice(1).filter((r) => r.some((c) => String(c).trim())).map((r) => {
        const cells = r.map((c, i) => [String(head[i] ?? '').trim(), String(c ?? '').trim()]).filter(([, v]) => v);
        return entry(cells.map(([h, v]) => (h ? `${h}: ${v}` : v)).join(' | ').slice(0, 700), r.join(' ').slice(0, 700), r.join(' ').includes('연결') ? 1.15 : 1);
      });
      rowCache.set(f, list);
    }
    return list;
  });
}

const period = (title: string) => title.match(/20\d{2}|[1-4](?=\s*분기|Q)|Q[1-4]/gi)?.join('') || '';

function siteEntries(site: SiteContent, lang: string): Entry[] {
  let byLang = siteCache.get(site);
  if (!byLang) siteCache.set(site, byLang = {});
  if (!byLang[lang]) {
    const newest = (kind: string) => site.docs.filter((d) => d.kind === kind && d.lang === lang && d.chunks.length).map((d) => d.date).sort().pop() || '';
    const old = `${new Date().getFullYear() - 1}`; // 재작년 이전 자료는 뒤로
    byLang[lang] = [
      ...site.texts.filter((t) => t.lang === lang).map((t) => entry(`[${t.title}${t.date ? `, ${t.date}` : ''}] (${t.url})\n${t.text}`, `${t.title} ${t.title} ${t.text}`, 1.1)),
      ...site.docs.filter((d) => d.lang === lang).flatMap((d) => {
        // 분기마다 나오는 자료는 최신본을 조금 더 앞세운다 (질문에 분기가 있으면 제목의 분기가 우선된다)
        const boost = (d.kind === 'script' || d.kind === 'letter') && d.date < newest(d.kind) ? 0.85 : d.date && d.date < old ? 0.7 : 1;
        return d.chunks.map((c) => entry(`[${d.title}${d.date ? `, ${d.date}` : ''}, ${c.page}쪽] (${d.url})\n${c.text}`, `${d.title} ${period(d.title)} ${c.text}`, boost, d));
      }),
    ];
  }
  return byLang[lang];
}

const WANTS_FILE = /자료|파일|다운|링크|보고서|스크립트|음성|발표|레터|letter|book|북|pdf|factsheet|팩트시트|script|report|presentation|download/i;

function fileLinks(site: SiteContent, query: string, q: string[]): string {
  if (!WANTS_FILE.test(query)) return '';
  const entries = site.docs.map((d) => entry(`- ${d.title}${d.date ? ` (${d.date})` : ''}: ${d.url}`, `${d.title} ${d.kind === 'deckKo' ? '발표자료 프레젠테이션' : ''} ${d.date}`));
  return rank(entries, q).slice(0, 8).map((r) => r.e.line).join('\n');
}

function take(ranked: { e: Entry; score: number }[], max: number, floor: number): string[] {
  const out: string[] = [];
  let len = 0;
  for (const r of ranked) {
    if (r.score < ranked[0].score * floor) break;
    if (len + r.e.line.length > max) continue;
    out.push(r.e.line);
    len += r.e.line.length + 1;
  }
  return out;
}

/** 기존 검색 결과(base) 앞에 핵심 재무지표 표, 질문에 잘 맞는 행, 홈페이지 자료를 붙인다. */
export function withSiteContext(base: string, files: DataFile[], site: SiteContent | null, query: string): string {
  const q = [...new Set(tokens(query, true))];
  const metrics = keyMetrics(files);
  const join = (...list: string[]) => list.filter(Boolean).join('\n\n');
  const rest = (front: string) => base.slice(0, Math.max(0, MAX_CONTEXT - front.length - 2));
  if (q.length === 0) return join(metrics, rest(metrics));
  const parts: string[] = [];
  const rows = take(rank(rowEntries(files), q), MAX_ROWS, 0.6);
  if (rows.length) parts.push(`### 질문과 가장 가까운 수치 (우선 확인) ###\n${rows.join('\n')}`);
  if (site) {
    const chunks = take(rank(siteEntries(site, /[가-힣]/.test(query) ? 'ko' : 'en'), q), MAX_CHUNKS, 0.45);
    if (chunks.length) {
      parts.push(`### KCC IR 홈페이지 공개 자료 ###\n회사가 공개한 문서에서 발췌한 내용이다. 그래프와 표는 글자 순서가 섞였을 수 있으므로 수치는 다른 항목의 데이터를 우선하고, 설명·정책·일정은 이 내용을 우선 인용한다. 자료마다 날짜가 다르므로 내용이 엇갈리면 최신 자료를 따르고, 오래된 자료를 쓸 때는 작성 시점을 밝힌다. 괄호 안 주소는 원문 링크다.\n\n${chunks.join('\n\n')}`);
    }
    const links = fileLinks(site, query, q);
    if (links) parts.push(`### 홈페이지 자료 링크 (자료를 찾는 질문이면 안내) ###\n${links}`);
  }
  // 맞는 자료가 없으면 base 의 '찾을 수 없습니다' 문구를 남겨 서버가 웹 검색을 쓰게 한다
  if (!parts.length) return join(metrics, rest(metrics));
  const front = join(metrics, ...parts);
  if (base.includes('질문과 관련된 데이터를 찾을 수 없습니다')) return front;
  return join(front, rest(front));
}
