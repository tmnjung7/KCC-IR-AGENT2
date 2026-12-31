#!/usr/bin/env python3
"""홈페이지가 공개하는 factsheets.json에서 가장 최근 팩트시트 PDF 주소를 찾아 출력한다."""
import json, sys, urllib.request
from urllib.parse import urljoin

SOURCE = 'https://kccir.co.kr/factsheets.json'


def latest(items, base=SOURCE):
    if not items:
        raise ValueError('목록이 비어 있습니다.')
    url = urljoin(base, max(items, key=lambda i: i['period'])['url'])
    if not url.startswith('https://') or any(c.isspace() for c in url):
        raise ValueError(f'주소가 올바르지 않습니다: {url!r}')
    return url


if __name__ == '__main__':
    try:
        with urllib.request.urlopen(urllib.request.Request(SOURCE, headers={'User-Agent': 'IRON-factsheet-import'}), timeout=30) as r:
            print(latest(json.load(r)))
    except Exception as e:
        sys.exit(f'{SOURCE} 에서 팩트시트 목록을 읽지 못했습니다: {e}')
