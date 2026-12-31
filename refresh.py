"""Refresh public observations in the standalone site. Python >= 3.9 and curl."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import html
import os
import json
from pathlib import Path
import re
import subprocess
import time
import threading

BJT = timezone(timedelta(hours=8))
TODAY = datetime.now(BJT).date()
STAMP = TODAY.isoformat()
COUNTRIES = 'us jp br id in gb kr de fr mx th ph sa au ca tw vn tr es my it za'.split()
REPORT = 'https://www.narku.com/'
MISSING = set('microdrama dramadash flicktv reelsaga rapidtv sodareels dramapops storyreel flash'.split())
FREE = set('FR PI ML KU DR DO QU FD HM RG HAR HRM MND'.split())
ALIAS = {'candyjartv': 'candyjar', 'hotminidrama': 'hotmini'}
STORE_LOCK = threading.Lock()
MARKER = 'id="snapshot">'


def get(url):
    # No authentication, no shell, no redirects outside HTTPS.
    if url.startswith('https://apps.apple.com/'):
        # Spread requests to the storefront, independently of iTunes and Play.
        with STORE_LOCK:
            time.sleep(0.73)
    r = subprocess.run(['curl', '-q', '-fsSL', '--proto', '=https', '--compressed',
                        '--max-filesize', '16000000', '--connect-timeout', '6',
                        '--max-time', '17', '--retry', '1', '--retry-max-time', '20',
                        url], capture_output=True, timeout=41)
    if r.returncode:
        raise ValueError('unavailable')
    return r.stdout.decode('utf-8', 'replace')


def guarded(fn, *args):
    try:
        return fn(*args)
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError,
            OSError, subprocess.SubprocessError):
        return None


def plain(s):
    return ' '.join(html.unescape(re.sub(r'<[^>]*>', ' ', s)).split())


def report(s, catalog, markets, paid):
    tables = []
    for t in re.findall(r'<table\b.*?</table>', s, re.S)[:6]:
        tables.append([[plain(c) for c in re.findall(r'<t[dh]\b[^>]*>(.*?)</t[dh]>', r, re.S)]
                       for r in re.findall(r'<tr\b.*?</tr>', t, re.S)])
    mapping = {}
    for r in tables[1 if paid else 2][1:]:
        for code, name in zip(r[::2], r[1::2]):
            key = re.sub('[^a-z0-9]', '', name.lower())
            mapping[code] = ALIAS.get(key, key)
    result = {}
    for j, i in enumerate([0, 1, 2] if paid else [0, 2]):
        head, *body = tables[j + 3]
        if len(set(head)) != len(head) or len(body) < 25:
            raise ValueError('layout')
        for row in body:
            if not row or row[0] not in markets:
                continue
            if len(head) != len(row):
                raise ValueError('cell mismatch')
            for code, cell in zip(head[1:], row[1:]):
                k = mapping.get(code)
                if k not in catalog or k in MISSING or not re.fullmatch(r'#[1-9]\d{0,4}', cell):
                    continue
                if not paid and code not in FREE:
                    continue
                if paid and k in ['freereels', 'minidrama', 'vegadrama']:
                    continue
                result.setdefault(row[0], {}).setdefault(k, [None]*3)[i] = int(cell[1:])
    if len(result) < 20 or sum(map(len, result.values())) < (180 if paid else 40):
        raise ValueError('insufficient coverage')
    return result


def charts(d):
    refs = {}
    home = get(REPORT)
    for n, label, day in re.findall(
            r'href="(?:https://(?:www\.)?narku\.com)?/archives/(\d+)/?"[^>]*>\s*([付免])费短剧出海竞品日报\s*(\d{4}-\d\d-\d\d)', home):
        if STAMP >= day >= max(d['days']) and date.fromisoformat(day) <= TODAY:
            refs.setdefault(day, {})['paid' if label == '付' else 'free'] = int(n)
    valid = False
    for day in sorted(refs):
        pieces = {}
        for kind, n in refs[day].items():
            raw = guarded(get, REPORT + 'archives/' + str(n))
            expected = ('付' if kind == 'paid' else '免') + '费短剧出海竞品日报'
            if raw and re.search(r'<title>\s*' + expected + r'\s*' + day, raw):
                rows = guarded(report, raw, d['catalog'], d['markets'], kind == 'paid')
                if rows:
                    pieces[kind] = rows
        # A free-only report has no grossing chart. Wait for the paid report.
        if 'paid' not in pieces or not set(d['sources'].get(day, {})).issubset(pieces):
            valid = False
            continue
        ranks = {}
        for rows in pieces.values():
            for c, apps in rows.items():
                for key, values in apps.items():
                    target = ranks.setdefault(c, {}).setdefault(key, [None]*3)
                    for col, value in enumerate(values):
                        if value is not None:
                            target[col] = value
        d['days'][day] = ranks
        d['sources'][day] = {kind: refs[day][kind] for kind in pieces}
        valid = len(pieces) == 2 and (TODAY - date.fromisoformat(day)).days <= 2
    for day in sorted(d['days'])[:-120]:
        d['days'].pop(day)
        d['sources'].pop(day, None)
    return valid


def apple(c, apps):
    index = {a['iosId']: a for a in apps}
    raw = json.loads(get('https://itunes.apple.com/lookup?id=' + ','.join(index) + '&country=' + c))
    hits = 0
    for row in raw['results']:
        a = index.get(str(row.get('trackId')))
        if not a or a['bundle'] != row.get('bundleId'):
            continue
        score, count = round(float(row['averageUserRating']), 2), int(row['userRatingCount'])
        if not 0 <= score <= 5 or count < 0:
            continue
        market = c.upper()
        a['ratings'][market] = [score, count]
        a.setdefault('ratingDates', {})[market] = STAMP
        hits += 1
        if market == a['iosMarket']:
            ver = row['version']
            updated = date.fromisoformat(row['currentVersionReleaseDate'][:10]).isoformat()
            if not re.fullmatch(r'[a-zA-Z0-9 ._()-]{1,40}', ver) or updated < a['updated']:
                continue
            a.update(version=ver, updated=updated, size=round(int(row['fileSizeBytes'])/1e6, 1))
            a['languages'] = [x for x in row['languageCodesISO2A'] if re.fullmatch('[A-Z]{2}', x)]
            a['history'] = ([[updated, ver]] + [i for i in a['history'] if i[1] != ver])[:30]
            a.setdefault('checked', {})['iOS'] = STAMP
    return hits >= 5


def ios(apps):
    n = 0
    for country in COUNTRIES:
        n += bool(guarded(apple, country, apps))
        time.sleep(3.3)
    return n


def play(a):
    s = get('https://play.google.com/store/apps/details?id=' + a['gpId'] + '&hl=en&gl=' + a['gpMarket'])
    data = json.loads(re.search(r'<script type="application/ld\+json".*?>(.*?)</script>', s, re.S)[1])
    body = plain(s[s.index('<h1'):s.index('<h1') + 300000])
    bucket = re.search(r'(\d+(?:[.]\d+)?[KMB]?\+) Downloads', body)
    changed = re.search(r'Updated on ([A-Z][a-z]{2} \d+, 20\d\d)', body)
    if not bucket or not changed or data.get('@type') != 'SoftwareApplication':
        return False
    values = data.get('aggregateRating', {})
    if values:
        score, count = round(float(values['ratingValue']), 2), int(values['ratingCount'])
        if 0 <= score <= 5 and count >= 0:
            a.update(gpRating=score, gpCount=count)
    a.update(bucket=bucket[1], gpDate=datetime.strptime(changed[1], '%b %d, %Y').date().isoformat(),
             ads='Contains ads' in body[:300], iap='In-app purchases' in body[:300])
    a.setdefault('checked', {})['Google Play'] = STAMP
    return True


def product(a, market, keywords):
    prefix = 'https://apps.apple.com/' + market.lower() + '/app/'
    s = get(prefix + 'id' + a['iosId'] + ('' if market == 'US' else '?l=en'))
    pairs = re.findall(r'<div class="text-pair [^"]+"><span>([^<]*)</span>\s*<span>([^<]+)</span>', s)
    entries = list(dict.fromkeys((plain(n), plain(v)) for n, v in pairs
                  if len(n) <= 180 and len(v) <= 45 and re.search(r'\d', v)))
    if entries:
        a['prices'][market] = entries[:20]
        a.setdefault('priceDates', {})[market] = STAMP
    review = False
    if market == 'US':
        detail = guarded(get, prefix + a['iosId'] + '?see-all=reviews&platform=iphone')
        seen = {}
        for page in [detail or '', s]:
            for m in re.finditer(r'"review":(?=\{"\$kind":"Review")', page):
                item = json.JSONDecoder().raw_decode(page, m.end())[0]
                msg = (item.get('title') or '') + ' ' + (item.get('contents') or '')
                day = date.fromisoformat(item['date'][:10]).isoformat()
                if item['rating'] in range(1, 6):
                    seen[item['id']] = [day, item['rating'], int(bool(item.get('response'))),
                        [k for k, pattern in keywords.items() if re.search(r'\b(?:'+pattern+r')\b', msg, re.I)]]
        if seen and (detail or not a['reviews']):
            a['reviews'] = sorted(seen.values(), reverse=True)[:100]
            a.setdefault('checked', {})['美区评论'] = STAMP
            review = True
    return bool(entries), review


def refresh(d):
    apps = list(d['catalog'].values())
    ios_apps = [a for a in apps if a.get('iosId')]
    gp_apps = [a for a in apps if a.get('gpId')]
    prices = [(a, c) for a in ios_apps for c in dict.fromkeys([*a['prices'], 'GB'])
              if c != 'GB' or c in a['ratings']]
    prices.sort(key=lambda job: {'GB': 0, 'US': 1}.get(job[1], 2))
    expected = {i for i, (a, c) in enumerate(prices) if a['prices'].get(c)}
    expected_reviews = {i for i, (a, c) in enumerate(prices) if c == 'US' and a['reviews']}
    with ThreadPoolExecutor(3) as pool, ThreadPoolExecutor(3) as store:
        rankings = pool.submit(guarded, charts, d)
        apple_regions = pool.submit(ios, ios_apps)
        google = pool.submit(lambda: sum(bool(guarded(play, a)) for a in gp_apps))
        def read(job):
            return guarded(product, *job, d['keywords'])
        results = list(store.map(read, prices))
        missed = [i for i, item in enumerate(results) if item is None
                  or (i in expected_reviews and not item[1]) or (i in expected and not item[0])]
        print('Store checks to retry:', len(missed), flush=True)
        if 0 < len(missed) <= 65:
            time.sleep(35)
            for i, row in zip(missed, store.map(read, [prices[i] for i in missed])):
                if results[i] is None:
                    results[i] = row
                elif row:
                    results[i] = tuple(a or b for a, b in zip(results[i], row))
    stats = dict(rankOK=bool(rankings.result()), ios=apple_regions.result(), play=google.result(),
                 prices=sum(bool(x and x[0]) for x in results),
                 reviews=sum(bool(x and x[1]) for x in results),
                 ukPrices=sum(bool(row and row[0] and c == 'GB') for (_, c), row in zip(prices, results)),
                 failedPages=sum(x is None for x in results))
    print('Source coverage', stats, flush=True)
    if not any(stats[k] for k in ['ios','rankOK','play','reviews','prices']):
        raise SystemExit('No usable sources. Leaving the prior release untouched.')
    complete = (stats['rankOK'] and stats['ios'] == len(COUNTRIES) and stats['play'] == len(gp_apps)
                and not stats['failedPages']
                and all(results[i][0] for i in expected)
                and all(results[i][1] for i in expected_reviews))
    latest = max(d['days'])
    stats.update(at=datetime.now(BJT).strftime('%Y-%m-%d %H:%M'), latest=latest,
                 markets=len(d['days'][latest]), apps=len(apps), status='ok' if complete else 'partial')
    d['sync'] = stats
    return stats


def publish(site):
    page = site / 'index.html'
    prefix, rest = page.read_text().split(MARKER, 1)
    raw, suffix = rest.split('</script>', 1)
    d = json.loads(raw)
    assert d['online'] and not d['legacy'] and not d['evidence']
    if (os.environ.get('GITHUB_EVENT_NAME') == 'schedule' and
            d.get('sync', {}).get('at', '') >= STAMP + ' 06:00' and (site / 'status.json').exists()):
        print('Release already collected today')
        return
    stats = refresh(d)
    assert len(d['days']) >= 30 and len(d['catalog']) >= 54 and d['days'].keys() == d['sources'].keys()
    payload = json.dumps(d, ensure_ascii=False, separators=(',', ':'), allow_nan=False).replace('<', r'\u003c')
    page.write_text(prefix + MARKER + payload + '</script>' + suffix)
    (site / 'status.json').write_text(json.dumps(stats, indent=2) + '\n')
    print('Release', stats)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--site', type=Path, default=Path('site'))
    publish(parser.parse_args().site)
