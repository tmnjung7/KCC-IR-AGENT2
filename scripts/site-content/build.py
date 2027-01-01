#!/usr/bin/env python3
"""홈페이지에 공개된 자료를 챗봇이 읽을 수 있는 site-content.json 으로 만든다.

사용: build.py 출력파일 [목록파일]
  - 목록은 홈페이지가 배포 때 내보내는 https://kccir.co.kr/ir-content.json (시험할 때는 파일로 지정)
  - PDF 는 글자를 뽑아 담는다. 그림으로만 된 자료(실적발표 슬라이드, IR BOOK)와 음성은 링크만 담는다.
  - 출력파일이 이미 있으면 바뀌지 않은 PDF 는 다시 읽지 않는다.
  - 팩트시트 숫자는 따로 검산해 CSV 로 넣으므로 여기서는 링크만 담는다.
"""
import json, re, subprocess, sys, tempfile, urllib.request
from pathlib import Path
from urllib.parse import urlparse

SOURCE = 'https://kccir.co.kr/ir-content.json'
HOSTS = {'kccir.co.kr', 'www.kccir.co.kr', 'file.irgo.co.kr'}
LINK_ONLY = {'factsheet', 'audio', 'attachment', 'deckEn'}
COLUMNS = {'letter', 'deckKo'}   # 여러 단으로 편집된 자료는 단 순서대로, 나머지는 표의 행을 살려서 읽는다
MIN_LETTERS_PER_PAGE = 150       # 이보다 적으면 그림 위주 자료로 본다
CHUNK = 900
TABLE_CHUNK = 2500
MAX_PDF = 60 * 1024 * 1024
VERSION = 1                      # 읽는 방법을 바꾸면 올린다 (모든 PDF 를 다시 읽음)


def request(url, method='GET'):
    if urlparse(url).scheme != 'https' or urlparse(url).hostname not in HOSTS:
        raise ValueError(f'허용하지 않는 주소: {url}')
    return urllib.request.urlopen(urllib.request.Request(url, method=method, headers={'User-Agent': 'IRON-site-content'}), timeout=90)


def fingerprint(url):
    with request(url, 'HEAD') as r:
        h = r.headers
        return '|'.join([str(VERSION), h.get('ETag') or h.get('Last-Modified') or '', h.get('Content-Length') or ''])


def squeeze(line):
    line = re.sub(r'(https?://)?kccworld\.irpage\.co\.kr\S*', 'https://kccir.co.kr', line)  # 옛 IR 페이지 주소
    return re.sub(r'\s{2,}', '  ', line.replace('\x00', '')).strip()


def pdf_pages(url, layout):
    with request(url) as r:
        data = r.read(MAX_PDF + 1)
    if len(data) > MAX_PDF or not data.startswith(b'%PDF'):
        raise ValueError('PDF 가 아니거나 너무 큽니다')
    with tempfile.NamedTemporaryFile(suffix='.pdf') as f:
        f.write(data)
        f.flush()
        out = subprocess.run(['pdftotext', *(['-layout'] if layout else []), '-enc', 'UTF-8', f.name, '-'],
                             check=True, capture_output=True, timeout=180).stdout.decode('utf-8', 'replace')
        made = created(f.name)
    pages = out.split('\f')
    return (pages[:-1] if len(pages) > 1 else pages), made


def split(lines, size):
    """줄을 모아 size 글자 안팎의 조각으로 나눈다."""
    chunks, cur = [], ''
    for line in lines:
        if cur and len(cur) + len(line) > size:
            chunks.append(cur)
            cur = ''
        cur += ('\n' if cur else '') + line
    return chunks + [cur] if cur else chunks


def table_head(lines):
    """표의 첫 숫자 행 앞부분(제목, 기간, 단위, 열 이름). 이어지는 조각에도 붙여 어느 기간 숫자인지 알게 한다."""
    for i, line in enumerate(lines[:20]):
        if len(re.findall(r'\d{1,3}(?:,\d{3})+', line)) >= 2:
            return lines[:i]
    return []


def created(path):
    """게시일이 없는 자료(보고서)는 PDF 를 만든 날짜를 쓴다. 오래된 자료임을 답변할 때 알 수 있어야 한다."""
    info = subprocess.run(['pdfinfo', '-isodates', path], capture_output=True, text=True, timeout=60).stdout
    m = re.search(r'CreationDate:\s+(\d{4})-(\d\d)-(\d\d)', info)
    return '.'.join(m.groups()) if m else ''


def extract(doc):
    """[{page, text}] 를 돌려준다. 글자가 거의 없는 자료는 빈 목록."""
    raw, made = pdf_pages(doc['url'], doc['kind'] not in COLUMNS)
    filed = re.match(r'\s*케이씨씨 / (20\d\d\.\d\d\.\d\d) ', raw[0])  # DART 에서 받은 PDF 는 첫 줄에 제출일이 있다
    doc['date'] = doc['date'] or (filed[1] if filed else made)
    pages = [[s for s in map(squeeze, p.split('\n')) if s] for p in raw]
    letters = len(re.findall('[가-힣A-Za-z]' if doc['lang'] == 'en' else '[가-힣]', ' '.join(' '.join(p) for p in pages)))
    if not pages or letters / len(pages) < MIN_LETTERS_PER_PAGE:
        return []
    if doc['kind'] == 'finstat':
        head = table_head(pages[0])
        chunks = [(n, c) for n, p in enumerate(pages, 1) for c in split(p, TABLE_CHUNK)]
        return [{'page': n, 'text': c if i == 0 else '\n'.join([*head, c])} for i, (n, c) in enumerate(chunks)]
    return [{'page': n, 'text': c} for n, p in enumerate(pages, 1) for c in split(p, CHUNK)]


def build(content, old):
    before = {d['url']: d for d in old.get('docs', [])}
    docs = []
    for d in content['docs']:
        doc = {k: str(d.get(k, '')) for k in ('kind', 'title', 'date', 'url', 'lang')}
        doc.update(key='', chunks=[])
        if doc['kind'] not in LINK_ONLY and urlparse(doc['url']).path.lower().endswith('.pdf'):
            prev = before.get(doc['url'], {})
            try:
                doc['key'] = fingerprint(doc['url'])
                if prev.get('key') == doc['key']:
                    doc.update(chunks=prev['chunks'], date=doc['date'] or prev['date'])
                else:
                    doc['chunks'] = extract(doc)
                    print(f"읽음: {doc['title']} (조각 {len(doc['chunks'])}개)")
            except Exception as e:  # 한 파일이 안 열려도 나머지는 반영하고, 다음 실행에서 다시 시도한다
                doc.update(key=prev.get('key', ''), chunks=prev.get('chunks', []), date=doc['date'] or prev.get('date', ''))
                print(f"::warning::{doc['title']} 을(를) 읽지 못해 이전 내용을 유지합니다: {e}")
        docs.append(doc)
    texts = [{k: str(t.get(k, '')) for k in ('title', 'date', 'url', 'lang', 'text')} for t in content['texts']]
    return {'docs': docs, 'texts': texts}


def main():
    out = Path(sys.argv[1])
    try:
        if len(sys.argv) > 2:
            content = json.loads(Path(sys.argv[2]).read_text('utf-8'))
        else:
            with request(SOURCE) as r:
                content = json.load(r)
        if not content['docs'] or not content['texts']:
            raise ValueError('목록이 비어 있습니다')
    except Exception as e:
        print(f'::warning::{SOURCE} 를 읽지 못해 이번에는 건너뜁니다: {e}')
        return
    old = json.loads(out.read_text('utf-8')) if out.exists() else {}
    out.write_text(json.dumps(build(content, old), ensure_ascii=False, indent=0) + '\n', 'utf-8')
    print(f"자료 {len(content['docs'])}건, 글 {len(content['texts'])}건")


if __name__ == '__main__':
    main()
