import base64
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import sports_88 as sports

spec = importlib.util.spec_from_file_location('sports_sync', ROOT / 'scripts/sync-live.py')
sync = importlib.util.module_from_spec(spec); spec.loader.exec_module(sync)
NOW = datetime(2026, 10, 16, 20, 0, tzinfo=sports.ZONE)
MEDIA = 'https://cdn.example.com/live.m3u8?sign=a%2Bb%2F&expires=1'


def response(links):
    body = json.dumps({'shareStatus': 0, 'shareStatusCheck': 0, 'links': links}, ensure_ascii=False).encode()
    return json.dumps({'data': 'abcdef' + base64.b64encode(body).decode() + 'YZ'}).encode()


def wrapper(address):
    encoded = base64.b64encode(base64.b64encode(address[::-1].encode())[::-1]).decode()
    from urllib.parse import quote
    return sports.WRAPPER + '?id=' + quote(encoded, safe='')


def listing(*entries):
    return ('<ul class="list-group">' + ''.join(entries) + '</ul>').encode()


def date(day):
    return '<li class="live-list-group-time">' + day + '</li>'


def game(key='123', label='NBA常规赛', at='19:35', team1='甲队', team2='乙队', status='直播中'):
    return f'''<li class="list-group-item group-game-item"><span class="game-type">{label}</span>
        <div class="category-game-time">{at}</div><span class="team-name">{team1}</span>
        <img data-src="https://images.example.com/logo.png"><span class="team-name">{team2}</span>
        <a href='/live/{key}/play'>{status}</a></li>'''


def source(kind='NBA'):
    return {'id': 'sports-' + kind.lower(), 'name': kind, 'url': sports.PAGES[kind], 'kind': kind,
            'format': '88zhibo', 'enabled': True, **({'retireMissing': True} if kind != 'channels' else {})}


def config():
    return {'version': 1, 'playlist': 'data/live.m3u', 'automaticSyncEnabled': True,
            'sources': [source(), {'id': 'other', 'name': '手工上游', 'url': 'https://example.com/list', 'format': 'm3u'}],
            'mergePolicy': {'sourceOrder': ['sports-nba', 'other']},
            'normalization': {'groupOrder': ['体育', 'NBA赛事', 'CBA赛事', '综合频道']}}


class Sports88Tests(unittest.TestCase):
    def test_public_88player_validates_video_and_preserves_signature(self):
        from urllib.parse import quote
        base = 'https://play.88player.top/m3u8.html?url='
        good = base + quote(MEDIA, safe='')
        lines = sports.decode_lines(response([
            {'url': good, 'shareLock': 1}, {'url': good.replace('.top/', '.top.invalid/')},
            {'url': base + 'http://127.0.0.1/a.m3u8'}, {'url': good + '&url=other'},
            {'url': base + 'https://['}, {'url': good}, {'url': good}
        ]), sports.KANQIU)
        self.assertEqual([(MEDIA, {'Referer': 'https://play.88player.top/', 'Origin': 'https://play.88player.top',
                                    'User-Agent': sports.UA})], lines)


    def test_public_payload_keeps_signed_url_and_wrapper_headers_and_skips_gated_ads(self):
        parsed = sports.decode_lines(response([
            {'url': wrapper(MEDIA), 'name': '高清', 'shareLock': 0},
            {'url': '/#'}, {'url': 'https://ads.example.com/install.apk'},
            {'url': 'https://another.example.com/a.m3u8', 'shareLock': 1},
            {'url': 'https://another.example.com/a.m3u8', 'shareLock': 'unlock-required'},
            {'url': 'http://127.0.0.1/private.m3u8'},
        ]))
        self.assertEqual(1, len(parsed)); self.assertEqual(MEDIA, parsed[0][0])
        self.assertEqual('https://cloud.yumixiu768.com/', parsed[0][1]['Referer'])
        self.assertEqual('https://cloud.yumixiu768.com', parsed[0][1]['Origin'])
        self.assertEqual([], sports.decode_lines(response(None)))
        for payload in [b'<html>error</html>', b'{}', b'{"data":"not-an-encoded-payload"}', response({})]:
            with self.assertRaises(ValueError): sports.decode_lines(payload)

    def test_schedule_keeps_league_time_logo_and_excludes_old_finished_and_other_leagues(self):
        body = listing(date('2026-10-15'), game('1'), date('2026-10-16'),
                       game('2', status='已结束'), game('3', label='WNBA常规赛'),
                       game('4', label='CBA常规赛'), game('5'), date('2026-10-18'), game('6'))
        rows = sports.schedule(body, 'NBA', NOW)
        self.assertEqual(['https://www.88zhibo.tv/live/5/play'], [row['url'] for row in rows])
        self.assertEqual('10-16 19:35 甲队 vs 乙队', rows[0]['name'])
        self.assertEqual('NBA赛事', rows[0]['group'])
        self.assertEqual('https://images.example.com/logo.png', rows[0]['logo'])
        self.assertEqual(1, len(sports.schedule(body, 'CBA', NOW)))
        with self.assertRaises(ValueError): sports.schedule(b'<html>maintenance</html>', 'NBA', NOW)

    def test_ingest_requires_video_evidence_and_publishes_stable_page_not_ticket(self):
        seen = []
        def fetch(url, headers, limit, prefix=False):
            seen.append((url, headers, prefix))
            if '/match/' in url: return listing(date('2026-10-16'), game())
            if url.endswith('/source'): return response([{'url': wrapper(MEDIA)}])
            if url == MEDIA: return b'#EXTM3U\n#EXTINF:6,\npart.ts?sign=one%2Btwo\n'
            if 'part.ts' in url: return bytes([0x47]) + bytes(187) + bytes([0x47]) + bytes(200)
            self.fail(url)
        payload = sports.fetch_playlist(source(), fetch, NOW)
        self.assertIn(b'/live/123/play', payload); self.assertNotIn(b'expires=', payload)
        self.assertIn('NBA赛事'.encode(), payload)
        self.assertTrue(any(prefix and url.endswith('part.ts?sign=one%2Btwo') for url, _, prefix in seen))
        self.assertIn(('https://www.88zhibo.tv/live/123/source', {'Referer': 'https://www.88zhibo.tv/live/123/play'}, False), seen)
        first, state, _ = sync.merge('#EXTM3U\n', config(), None, {'sports-nba': payload}, lambda s: s)
        self.assertIn('group-title="NBA赛事"', first)
        self.assertIn('x-source-name="NBA"', first)
        again, _, _ = sync.merge(first, config(), state, {'sports-nba': payload}, lambda s: s)
        self.assertEqual(first, again)

    def test_kanqiu_cba_uses_only_its_own_schedule_api_and_verified_live_media(self):
        registry = json.loads((ROOT / 'data/live-sources.json').read_text())
        sync.builder.validate_live_sources(registry)
        entry = next(s for s in registry['sources'] if s['id'] == '88kanqiu-cba')
        self.assertTrue(entry['enabled'] and entry['retireMissing'])
        self.assertIn(entry['id'], registry['mergePolicy']['sourceOrder'])
        self.assertEqual('https://www.88kanqiu.tw/match/2/live', entry['url'])
        game_page = 'https://www.88kanqiu.tw/live/123/play'
        opened = False
        def fetch(url, headers, limit, prefix=False):
            if url == entry['url']:
                return listing(date('2026-10-16'), game(label='CBA常规赛').replace('https://images.example.com', ''),
                               game('456', label='CBA季后赛', status='已结束'), game('789', label='NBA常规赛'))
            if url == 'https://www.88kanqiu.tw/live/123/source':
                self.assertEqual(game_page, headers['Referer'])
                return response([{'url': MEDIA, 'shareLock': 0 if opened else 1}])
            self.assertEqual('https://www.88kanqiu.tw/', headers['Referer'])
            if url == MEDIA:
                return b'#EXTM3U\n#EXTINF:3,\npart.ts\n'
            self.assertEqual('https://cdn.example.com/part.ts', url)
            self.assertTrue(prefix)
            return b'G' + bytes(187) + b'G'
        self.assertEqual(b'#EXTM3U\n', sports.fetch_playlist(entry, fetch, NOW))
        opened = True
        payload = sports.fetch_playlist(entry, fetch, NOW)
        self.assertNotIn(b'sign=', payload)
        _, rows = sync.parse(payload.decode())
        self.assertEqual([game_page], [r['url'] for r in rows])
        self.assertEqual('88kanqiu-123', rows[0]['attrs']['tvg-id'])
        self.assertEqual('CBA赛事', rows[0]['attrs']['group-title'])
        self.assertEqual('https://www.88kanqiu.tw/logo.png', rows[0]['attrs']['tvg-logo'])

    def test_verified_simulcasts_keep_headers_and_do_not_import_unrelated_relays(self):
        import live_channels
        def row(group, name, key):
            return dict(group=group, name=name, urls=[key], headers={'Referer': key},
                        directives=['#KODIPROP:test=1'], origins={key: [key]})

        name = sports.schedule(listing(date('2026-10-16'), game('3', label='緯來體育台')),
                               'channels', NOW, sports.KANQIU)[0]['name']
        rows = [row('体育', name, '88kanqiu-sports'), row('体育', '纬来体育', '88-sports'),
                row('港澳台', '纬来体育台', 'subscription-notice'), row('港澳台', '纬来体育', 'no-signal'),
                row('抖音', '纬来体育', 'room'), row('CBA赛事', '纬来体育', 'event')]
        order = ['88-sports', '88kanqiu-sports']
        result = live_channels.public_channels(rows, {'mergePolicy': {'sourceOrder': order}})
        choices = [r for r in result if r['group'] == '体育' and r['name'] == '纬来体育']
        self.assertEqual(order, [r['headers']['Referer'] for r in choices])
        self.assertEqual(['#KODIPROP:test=1'], choices[1]['directives'])
        self.assertEqual(2, sum(r['group'] == '港澳台' for r in result))

    def test_kanqiu_channel_requires_actual_video_and_uses_its_own_origin(self):
        registry = json.loads((ROOT / 'data/live-sources.json').read_text())
        entry = next(s for s in registry['sources'] if s['id']=='88kanqiu-sports')
        def fetch(url, headers, limit, prefix=False):
            if url == entry['url']: return listing(date('2026-10-16'), game('3', label='纬来体育'))
            if url == sports.KANQIU + '/live/3/source': return response([{'url': MEDIA}])
            self.assertEqual(sports.KANQIU + '/', headers['Referer'])
            if url == MEDIA: return b'#EXTM3U\n#EXTINF:4,\npart.ts'
            self.assertTrue(prefix)
            return b'G' + bytes(187) + b'G'
        self.assertIn(b'https://www.88kanqiu.tw/live/3/play', sports.fetch_playlist(entry, fetch, NOW))
        with self.assertRaises(ValueError): sports.fetch_playlist(entry, fetch, NOW, lambda *a: False)
        with self.assertRaises(ValueError): sports.schedule_origin('channels', sports.KANQIU_CBA)

    def test_kanqiu_cba_registration_rejects_unlisted_hosts_paths_and_leagues(self):
        for kind, address in [('NBA', sports.KANQIU_CBA), ('CBA', sports.KANQIU + '/match/1/live'),
                              ('CBA', sports.KANQIU_CBA.replace('.tw/', '.tw.example.com/')),
                              ('CBA', sports.KANQIU_CBA + '?route=1'), ('CBA', sports.KANQIU_CBA.replace('https:', 'http:'))]:
            data = config()
            entry = data['sources'][0]
            entry.update(kind=kind, url=address)
            with self.assertRaises(ValueError):
                sync.builder.validate_live_sources(data)
            with self.assertRaises(ValueError):
                sports.fetch_playlist(entry, lambda *args: self.fail('unregistered host requested'), NOW)

    def test_same_cba_number_keeps_independent_origins_during_failure_and_retirement(self):
        data = config()
        legacy = source('CBA')
        extra = dict(legacy, id='88kanqiu-cba', name='88看球', url=sports.KANQIU_CBA)
        data['sources'] = [extra, legacy]
        data['mergePolicy']['sourceOrder'] = [extra['id'], legacy['id']]
        def fetch(url, headers, limit, prefix=False):
            return listing(date('2026-10-16'), game(label='CBA常规赛')) if '/match/' in url else response([{'url': MEDIA}])
        snapshots = {s['id']: sports.fetch_playlist(s, fetch, NOW, lambda *args: True) for s in data['sources']}
        first, state, _ = sync.merge('#EXTM3U\n', data, None, snapshots, lambda s: s)
        new_url = 'https://www.88kanqiu.tw/live/123/play'
        old_url = 'https://www.88zhibo.tv/live/123/play'
        self.assertEqual({new_url, old_url}, {row['url'] for row in sync.parse(first)[1]})
        # No payload for 88看球 means its connection failed. Only the other source retired.
        kept, state, _ = sync.merge(first, data, state, {legacy['id']: b'#EXTM3U\n'}, lambda s: s)
        self.assertEqual([new_url], [row['url'] for row in sync.parse(kept)[1]])
        swapped, _, _ = sync.merge(kept, data, state, {legacy['id']: snapshots[legacy['id']], extra['id']: b'#EXTM3U\n'}, lambda s: s)
        self.assertEqual([old_url], [row['url'] for row in sync.parse(swapped)[1]])

    def test_hls_rejects_html_replay_encrypted_private_and_invalid_segment(self):
        for manifest in [b'<html>denied</html>', b'#EXTM3U\n#EXT-X-ENDLIST\n',
                         b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="key"\n#EXTINF:6,\nsegment.ts',
                         b'#EXTM3U\n#EXTINF:6,\nhttp://192.168.1.2/private.ts',
                         b'#EXTM3U\n#EXTINF:6,\npart.ts']:
            def get(url, headers, limit, prefix=False): return b'<html>not video</html>' if prefix else manifest
            self.assertFalse(sports.playable(MEDIA, {}, get))

    def test_no_lines_is_valid_empty_event_snapshot_but_api_failure_is_not(self):
        def empty(url, headers, limit, prefix=False):
            return listing(date('2026-10-16'), game()) if '/match/' in url else response(None)
        self.assertEqual(b'#EXTM3U\n', sports.fetch_playlist(source(), empty, NOW))
        def broken(url, headers, limit, prefix=False):
            return listing(date('2026-10-16'), game()) if '/match/' in url else b'<html>403</html>'
        with self.assertRaises(ValueError): sports.fetch_playlist(source(), broken, NOW)
        with self.assertRaises(ValueError): sports.fetch_playlist(source('channels'), empty, NOW)

    def test_failed_manifest_and_segment_are_not_empty_event_snapshots(self):
        for stage in ('playlist', 'segment', 'html', 'menu'):
            def broken(url, headers, limit, prefix=False):
                if '/match/' in url:
                    if stage == 'menu': return listing('<li>maintenance</li>')
                    return listing(date('2026-10-16'), game())
                if url.endswith('/source'): return response([{'url': MEDIA}])
                if stage == 'html': return b'<html>temporarily unavailable</html>'
                if stage == 'playlist' or prefix: raise TimeoutError()
                return b'#EXTM3U\n#EXTINF:6,\npart.ts'
            with self.subTest(stage=stage), self.assertRaises(ValueError):
                sports.fetch_playlist(source(), broken, NOW)

    def test_slow_media_stops_new_requests_and_preserves_the_existing_snapshot(self):
        from unittest.mock import patch
        clock = [0]
        calls = []
        def slow(url, headers, limit, prefix=False):
            if '/match/' in url: return listing(date('2026-10-16'), game())
            if url.endswith('/source'): return response([{'url': MEDIA}, {'url': MEDIA + '&backup=1'}])
            calls.append(url)
            clock[0] += 25
            return b'#EXTM3U\n#EXTINF:5,\npart.ts'
        with patch.object(sports.time, 'monotonic', side_effect=lambda: clock[0]):
            with self.assertRaises(ValueError): sports.fetch_playlist(source(), slow, NOW)
        self.assertEqual([MEDIA], calls)

    def test_partial_snapshot_adds_healthy_games_without_retiring_old_ones(self):
        def fetch(url, headers, limit, prefix=False):
            if '/match/' in url: return listing(date('2026-10-16'), game(), game('456', team1='丙队'))
            return response([{'url': MEDIA if '/123/' in url else MEDIA.replace('live.', 'other.')}])
        def first(url, headers, limit, prefix=False):
            if '/match/' in url: return listing(date('2026-10-16'), game())
            return fetch(url, headers, limit, prefix)
        initial = sports.fetch_playlist(source(), first, NOW, lambda *args: True)
        partial = sports.fetch_playlist(source(), fetch, NOW, lambda url, *args: url != MEDIA)
        before, state, _ = sync.merge('#EXTM3U\n', config(), None, {'sports-nba': initial}, lambda s: s)
        after, state, report = sync.merge(before, config(), state, {'sports-nba': partial}, lambda s: s)
        self.assertEqual('partial', report['sources'][0]['status'])
        self.assertEqual(0, report['retiredEventChannels'])
        self.assertNotIn('INCOMPLETE-SPORTS', after)
        self.assertIn('/live/123/play', after)
        self.assertIn('/live/456/play', after)
        _, _, report = sync.merge(after, config(), state, {'sports-nba': b'#EXTM3U\n'}, lambda s: s)
        self.assertEqual(2, report['retiredEventChannels'])

    def test_hls_tries_later_rendition_and_recent_segments_with_original_headers(self):
        seen = []
        def fetch(url, headers, limit, prefix=False):
            seen.append(url)
            self.assertEqual({'Referer': 'https://example.com/'}, headers)
            if url == MEDIA:
                return b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=10\nbad.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=20\ngood.m3u8'
            if url.endswith('bad.m3u8') or url.endswith('gone.ts'): raise TimeoutError()
            if url.endswith('good.m3u8'):
                return b'#EXTM3U\n#EXTINF:3,\nold.ts\n#EXTINF:3,\ngone.ts\n#EXTINF:3,\nnew.ts?sign=a%2Bb'
            self.assertTrue(prefix)
            return b'G' + bytes(187) + b'G'
        self.assertTrue(sports.playable(MEDIA, {'Referer': 'https://example.com/'}, fetch))
        self.assertEqual('https://cdn.example.com/new.ts?sign=a%2Bb', seen[-1])
        self.assertFalse(any(x.endswith('old.ts') for x in seen))

    def test_expired_events_retire_only_their_routes_and_can_return_without_losing_edits(self):
        def fake(url, headers, limit, prefix=False):
            return listing(date('2026-10-16'), game()) if '/match/' in url else response([{'url': MEDIA}])
        payload = sports.fetch_playlist(source(), fake, NOW, lambda *args: True)
        first, state, _ = sync.merge('#EXTM3U\n', config(), None, {'sports-nba': payload}, lambda s: s)
        first = first.replace('10-16 19:35 甲队 vs 乙队', '我的比赛').replace('group-title="NBA赛事"', 'group-title="自选"')
        retired, state, report = sync.merge(first, config(), state, {'sports-nba': b'#EXTM3U\n'}, lambda s: s)
        self.assertNotIn('#EXTINF:', retired); self.assertEqual(1, report['retiredEventChannels'])
        restored, state, _ = sync.merge(retired, config(), state, {'sports-nba': payload}, lambda s: s)
        self.assertIn('我的比赛', restored); self.assertIn('group-title="自选"', restored)
        # Manual deletion is different from automatic retirement and stays deleted.
        deleted, _, report = sync.merge('#EXTM3U\n', config(), state, {'sports-nba': payload}, lambda s: s)
        self.assertNotIn('#EXTINF:', deleted); self.assertEqual(1, report['suppressedChannels'])

    def test_failed_snapshot_keeps_old_events_and_sports_only_skips_other_networks(self):
        def fake(url, headers, limit, prefix=False):
            return listing(date('2026-10-16'), game()) if '/match/' in url else response([{'url': MEDIA}])
        payload = sports.fetch_playlist(source(), fake, NOW, lambda *args: True)
        first, state, _ = sync.merge('#EXTM3U\n', config(), None, {'sports-nba': payload}, lambda s: s)
        kept, _, _ = sync.merge(first, config(), state, {}, lambda s: s)
        self.assertEqual(first, kept)
        def fetcher(item):
            self.assertEqual('sports-nba', item['id']); return b'#EXTM3U\n'
        payloads, failures = sync.download(config(), fetcher, state, sports_only=True)
        self.assertEqual({'sports-nba': b'#EXTM3U\n'}, payloads); self.assertFalse(failures)

    def test_retirement_cannot_be_enabled_for_an_ordinary_source(self):
        unsafe = config(); unsafe['sources'][1]['retireMissing'] = True
        with self.assertRaises(ValueError): sync.builder.validate_live_sources(unsafe)
        unsafe = config(); unsafe['sources'][0]['retireMissing'] = 'false'
        with self.assertRaises(ValueError): sync.builder.validate_live_sources(unsafe)

    def test_event_retirement_leaves_a_shared_route_and_manual_metadata_intact(self):
        def fake(url, headers, limit, prefix=False):
            return listing(date('2026-10-16'), game()) if '/match/' in url else response([{'url': MEDIA}])
        payload = sports.fetch_playlist(source(), fake, NOW, lambda *args: True)
        first, state, _ = sync.merge('#EXTM3U\n', config(), None, {'sports-nba': payload}, lambda s: s)
        shared = first.replace('x-source-id="sports-nba"', 'x-source-id="sports-nba,other"')
        output, state, _ = sync.merge(shared, config(), state, {'sports-nba': b'#EXTM3U\n'}, lambda s: s)
        self.assertIn('/live/123/play', output); self.assertIn('x-source-id="other"', output)
        self.assertNotIn('x-source-id="sports-nba,other"', output)
        self.assertEqual([], state['sources']['sports-nba']['retired'])

    def test_disabling_all_sports_is_a_successful_noop_for_the_half_hour_workflow(self):
        data = config(); data['sources'][0]['enabled'] = False
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); (root / 'data').mkdir()
            (root / 'data/live-sources.json').write_text(json.dumps(data))
            with patch.object(sys, 'argv', ['sync-live.py', '--root', str(root), '--sports-only']), redirect_stdout(StringIO()) as output:
                with patch.object(sync, 'download', side_effect=AssertionError('Disabled sources must not be fetched')):
                    sync.main()
            self.assertIn('全部停用', output.getvalue())


if __name__ == '__main__':
    unittest.main()
