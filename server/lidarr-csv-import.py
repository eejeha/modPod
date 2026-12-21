#!/usr/bin/env python3
"""Import Spotify CSV album references into Lidarr. Read-only unless --apply.
No dependencies beyond Python 3; no automatic search or file moves.
"""
import argparse
import csv
import getpass
import json
import ntpath
import os
import re
import sys
import time
import unicodedata
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def norm(value):
    value = unicodedata.normalize('NFKD', str(value or '').casefold())
    return ''.join(c for c in value if c.isalnum())


def artist_names(value):
    # Spotify exports normally separate multiple credited artists with semicolons.
    return {norm(value), *(norm(x) for x in value.split(';'))} - {''}


def read_csv(path):
    with open(path, encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        cols = {norm(x): x for x in reader.fieldnames or []}
        ac = next((cols[k] for k in ('artistnames', 'artistname', 'artists', 'artist') if k in cols), None)
        tc = next((cols[k] for k in ('albumname', 'album') if k in cols), None)
        if not ac or not tc:
            raise ValueError('Verwacht kolommen Artist Name(s) en Album Name.')
        rows = {}
        for row in reader:
            artist, album = (row.get(ac) or '').strip(), (row.get(tc) or '').strip()
            if artist and album:
                rows.setdefault((norm(artist), norm(album)), (artist, album))
        return list(rows.values())


def same_root(path, root):
    if not path:
        return False
    try:
        a, b = map(lambda x: ntpath.normcase(ntpath.normpath(x)), (path, root))
        return ntpath.commonpath([a, b]) == b
    except ValueError:
        return False


def exact_matches(items, artist, album):
    matches = {}
    for item in items:
        artist_obj = item.get('artist') or {}
        if (norm(item.get('title')) == norm(album)
                and norm(artist_obj.get('artistName')) in artist_names(artist)
                and item.get('foreignAlbumId') and artist_obj.get('foreignArtistId')):
            matches[item['foreignAlbumId']] = item
    return list(matches.values())


class Api:
    def __init__(self, base, key):
        self.base = base.rstrip('/') + '/api/v1/'
        self.key = key

    def call(self, endpoint, query=None, data=None, method=None):
        url = self.base + endpoint + ('?' + urlencode(query) if query else '')
        request = Request(url, data=json.dumps(data).encode() if data is not None else None,
                          method=method, headers={'X-Api-Key': self.key, 'Content-Type': 'application/json'})
        try:
            with urlopen(request, timeout=90) as response:
                content = response.read()
                return json.loads(content) if content else None
        except HTTPError as exc:
            # Never include headers in output.
            raise RuntimeError(f'HTTP {exc.code}: {exc.read(500).decode(errors="replace")}') from None
        except (URLError, TimeoutError) as exc:
            raise RuntimeError(f'Lidarr niet bereikbaar: {exc}') from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('csv', nargs='?', default=r'D:\Music\Playlists\Liked.csv')
    parser.add_argument('--url', default='http://localhost:8686')
    parser.add_argument('--root', default=r'D:\Music\Library\Albums')
    parser.add_argument('--limit', type=int, default=0, help='Maximum unieke artiest/album-paren; 0 = alles')
    parser.add_argument('--apply', action='store_true', help='Voeg albums toe en monitor ze; geen zoekactie starten')
    parser.add_argument('--quality', default='Lossless')
    parser.add_argument('--metadata', help='Naam van metadataprofiel; standaard root folder-profiel')
    parser.add_argument('--report', default=r'D:\Music\Data\lidarr-csv-report.csv')
    args = parser.parse_args()
    if args.limit < 0:
        parser.error('--limit moet 0 of positief zijn')
    rows = read_csv(args.csv)
    print(f'{len(rows)} unieke artiest/album-paren in CSV. ' + ('IMPORT' if args.apply else 'TEST (alleen lezen)'), flush=True)
    if not rows:
        return
    api = Api(args.url, os.environ.get('LIDARR_API_KEY') or getpass.getpass('Lidarr API key: '))
    roots = api.call('rootfolder')
    roots = [r for r in roots if ntpath.normcase(ntpath.normpath(r['path'])) == ntpath.normcase(ntpath.normpath(args.root))]
    if not roots:
        raise ValueError(f'Root folder niet ingesteld in Lidarr: {args.root}')
    quality = [p for p in api.call('qualityprofile') if norm(p.get('name')) == norm(args.quality)]
    if len(quality) != 1:
        raise ValueError(f'Kwaliteitsprofiel niet gevonden: {args.quality}')
    profiles = api.call('metadataprofile')
    if args.metadata:
        profiles = [p for p in profiles if norm(p.get('name')) == norm(args.metadata)]
    else:
        default_id = roots[0].get('defaultMetadataProfileId')
        if default_id:
            profiles = [p for p in profiles if p['id'] == default_id]
        else:
            standard = [p for p in profiles if norm(p.get('name')) == 'standard']
            profiles = standard or profiles
    if len(profiles) != 1:
        raise ValueError('Geef het metadataprofiel op met --metadata "NAAM".')
    artist_by_mbid = {a['foreignArtistId']: a for a in api.call('artist') if a.get('foreignArtistId')}
    # Existing albums may include unmonitored titles; avoid calling POST for an existing MBID.
    old = api.call('album')
    album_by_mbid = {a['foreignAlbumId']: a for a in old if a.get('foreignAlbumId')}
    local_by_title = {}
    for item in old:
        local_by_title.setdefault(norm(item.get('title')), []).append(item)
    report = Path(args.report)
    report.parent.mkdir(parents=True, exist_ok=True)
    stats = Counter()
    seen = set()
    if args.limit:
        rows = rows[:args.limit]
    with report.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['Artist', 'Album', 'Status', 'Lidarr album', 'MusicBrainz release group ID', 'Details'])
        def log(artist, album, status, match=None, details=''):
            match = match or {}
            stats[status] += 1
            print(f'[{status}] {artist} - {album}' + (f' | {details}' if details else ''), flush=True)
            writer.writerow([artist, album, status, match.get('title', ''), match.get('foreignAlbumId', ''), details])
            f.flush()
        for artist, album in rows:
            match = None
            try:
                matches = exact_matches(local_by_title.get(norm(album), []), artist, album)
                if not matches:
                    term = f'{artist.split(";")[0].strip()} {album}'
                    matches = exact_matches(api.call('album/lookup', {'term': term}), artist, album)
                    time.sleep(1)
                    if not matches:
                        matches = exact_matches(api.call('album/lookup', {'term': album}), artist, album)
                        time.sleep(1)
                if len(matches) != 1:
                    log(artist, album, 'GEEN MATCH' if not matches else 'MEERDERE MATCHES')
                    continue
                match = matches[0]
                mid = match['foreignAlbumId']
                if mid in seen:
                    log(artist, album, 'DUBBEL IN CSV', match)
                    continue
                seen.add(mid)
                metadata = match['artist']
                aid = metadata['foreignArtistId']
                existing_artist = artist_by_mbid.get(aid)
                # Refuse to alter paths or import into the Beets singles tree.
                if existing_artist and not same_root(existing_artist.get('path') or existing_artist.get('rootFolderPath'), args.root):
                    log(artist, album, 'ANDERE ROOT', match, existing_artist.get('path') or '')
                    continue
                existing_album = album_by_mbid.get(mid)
                if existing_album:
                    stat = existing_album.get('statistics') or {}
                    if stat.get('trackCount', 0) > 0 and stat.get('trackFileCount', 0) >= stat['trackCount']:
                        log(artist, album, 'AL COMPLEET', match)
                        continue
                    if existing_album.get('monitored'):
                        log(artist, album, 'AL GEMONITORD', match)
                        continue
                if not args.apply:
                    log(artist, album, 'ZOU MONITOREN' if existing_album else 'ZOU TOEVOEGEN', match,
                        'Artiest staat uit' if existing_artist and not existing_artist.get('monitored') else '')
                    continue
                if existing_album:
                    update = dict(existing_album)
                    update['monitored'] = True
                    api.call(f'album/{existing_album["id"]}', data=update, method='PUT')
                else:
                    artist_payload = dict(existing_artist or metadata)
                    if not existing_artist:
                        artist_payload.update(id=0, path='', rootFolderPath=args.root,
                                              qualityProfileId=quality[0]['id'], metadataProfileId=profiles[0]['id'],
                                              monitored=True, monitorNewItems='none',
                                              addOptions={'monitor': 'none', 'monitored': True,
                                                          'searchForMissingAlbums': False, 'albumsToMonitor': [mid]})
                    else:
                        artist_payload.pop('addOptions', None)
                    payload = dict(match)
                    payload.update(id=0, monitored=True, anyReleaseOk=True, artist=artist_payload,
                                   artistId=existing_artist['id'] if existing_artist else 0,
                                   addOptions={'searchForNewAlbum': False})
                    api.call('album', data=payload, method='POST')
                    # A new artist may now exist; refresh both references for subsequent rows.
                    result = api.call('album', {'foreignAlbumId': mid})
                    if result:
                        album_by_mbid[mid] = result[0]
                    if not existing_artist:
                        artist_by_mbid = {a['foreignArtistId']: a for a in api.call('artist') if a.get('foreignArtistId')}
                log(artist, album, 'GEMONITORD' if existing_album else 'TOEGEVOEGD', match,
                    'Artiest staat uit: controleer in Lidarr' if existing_artist and not existing_artist.get('monitored') else '')
                time.sleep(1)
            except RuntimeError as err:
                log(artist, album, 'FOUT', match, str(err))
                print('Gestopt na API-fout; rapport bevat de resultaten tot nu toe. Herhalen is veilig na controle.', flush=True)
                break
    print('\n' + '\n'.join(f'{k}: {v}' for k, v in stats.items()))
    print(f'Rapport: {report}')
    print('Geen downloadzoekactie gestart; controleer selectie en artiestmonitoring in Lidarr.')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, RuntimeError) as e:
        print(f'FOUT: {e}', file=sys.stderr)
        sys.exit(1)
