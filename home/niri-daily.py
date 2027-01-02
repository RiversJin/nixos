"""Daily scenery wallpaper and desktop palette; all state is local and replaceable."""
import argparse
import datetime as dt
import fcntl
import json
import html
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from PIL import Image, ImageStat

OUTPUTS = tuple(os.environ['NIRI_WALLPAPER_OUTPUTS'].split())
PRIMARY = OUTPUTS[0]
RECENT_LIMIT = int(os.environ['NIRI_WALLPAPER_RECENT_LIMIT'])
FILES = tuple(os.environ['NIRI_THEME_FILES'].split())


def run(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


def read_json(path, default):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def fetch(url, limit):
    # Use the same bounded curl download path on all hosts.
    data = subprocess.run([
        'curl', '--fail', '--location', '--silent', '--show-error',
        '--connect-timeout', '10', '--max-time', '45', '--retry', '2',
        '--retry-delay', '1', '--max-filesize', str(limit),
        '--user-agent', 'niri-daily-wallpaper/1.0', url,
    ], check=True, stdout=subprocess.PIPE).stdout
    if len(data) > limit:
        raise ValueError('Download exceeds size limit')
    return data


def wallhaven_page(page):
    url = ('https://wallhaven.cc/api/v1/search?q=landscape&purity=100'
           '&atleast=3840x2160&ratios=16x9&page=' + str(page))
    result = json.loads(fetch(url, 4 * 1024 * 1024))
    items = {}
    for item in result['data']:
        key = item['id']
        if (item['purity'] != 'sfw' or not re.fullmatch('[a-z0-9]{6}', key)
                or not suitable_size(item['dimension_x'], item['dimension_y'])
                or not re.fullmatch(r'https://w\.wallhaven\.cc/full/' + key[:2]
                                    + '/wallhaven-' + key + r'\.(?:jpg|jpeg|png|webp)', item['path'])):
            continue
        items['wh-' + key] = dict(id='wh-' + key, path=item['path'],
                                  url='https://wallhaven.cc/w/' + key)
    return items, int(result['meta']['last_page'])


def scenery_candidates():
    candidates = {}
    try:
        latest, last = wallhaven_page(1)
        candidates.update(latest)
        if last > 1:
            page = 2 + secrets.randbelow(last - 1)
            older, _ = wallhaven_page(page)
            candidates.update(older)
        if not candidates:
            raise ValueError('No suitable results')
    except Exception as error:
        print('Source warning: Wallhaven: ' + str(error), file=sys.stderr)

    for collection in ('dolomite-mountains', 'tropical', 'anime-scenery'):
        page = 'https://wallpapercg.com/' + collection + '-wallpapers'
        try:
            document = fetch(page, 4 * 1024 * 1024).decode('utf-8')
            for path, width, height, image_id in re.findall(
                    r'href="(/download/[^"<>]+-(\d+)x(\d+)-(\d+)\.(?:jpg|jpeg|png|webp))"', document):
                if suitable_size(int(width), int(height)):
                    key = 'cg-' + image_id
                    candidates[key] = dict(id=key, path=urllib.parse.urljoin(page, html.unescape(path)),
                                           url=page)
        except Exception as error:
            print('Source warning: ' + page + ': ' + str(error), file=sys.stderr)
    if not candidates:
        raise RuntimeError('No candidates from wallpaper sites')
    return list(candidates.values())


def suitable_size(width, height):
    return width >= 3840 and height >= 2160 and abs(width / height - 16 / 9) <= .03


def choose_image(state, old, items):
    recent = old.get('recent_ids', [])
    # Keep the entire history excluded even if a provider is temporarily offline.
    active_ids = old.get('active_ids', [v['id'] for v in old.get('outputs', {}).values()])
    blocked = set(active_ids) | set(recent)
    items = [x for x in items if re.fullmatch(r'cg-[0-9]+|wh-[a-z0-9]{6}', x.get('id', ''))
             and x['id'] not in blocked]
    if not items:
        raise RuntimeError('All available wallpapers are in recent history')
    secrets.SystemRandom().shuffle(items)
    cache = state / 'images'
    cache.mkdir(exist_ok=True)
    errors = []
    for item in items[:12]:
        try:
            url = urllib.parse.urlparse(item['path'])
            if url.scheme != 'https' or url.hostname not in ('wallpapercg.com', 'w.wallhaven.cc'):
                raise ValueError('Unexpected image host')
            suffix = Path(url.path).suffix.lower()
            if suffix not in ('.png', '.jpg', '.jpeg', '.webp'):
                raise ValueError('Unsupported wallpaper format')
            image = cache / (item['id'] + suffix)
            if not image.exists():
                data = fetch(item['path'], 40 * 1024 * 1024)
                temporary = image.with_suffix('.download')
                temporary.write_bytes(data)
                try:
                    with Image.open(temporary) as im:
                        im.verify()
                    with Image.open(temporary) as im:
                        if not suitable_size(im.width, im.height):
                            raise ValueError('Wallpaper does not meet 4K landscape requirements')
                    temporary.replace(image)
                finally:
                    temporary.unlink(missing_ok=True)
            return image, {'id': item['id'], 'source': item['url'], 'download': item['path'],
                           'date': dt.date.today().isoformat(), 'active_ids': active_ids,
                           'recent_ids': ([item['id']] + old.get('recent_ids', []))[:RECENT_LIMIT]}
        except Exception as error:
            errors.append(str(error))
    raise RuntimeError('No usable wallpaper: ' + '; '.join(errors))


def palette(image):
    data = json.loads(run('matugen', 'image', str(image), '--dry-run', '--source-color-index', '0',
                          '-m', 'dark', '-j', 'hex', stdout=subprocess.PIPE).stdout)
    colors = {k: v['dark']['color'] for k, v in data['colors'].items()}
    if not all(re.fullmatch(r'#[0-9a-fA-F]{6}', v) for v in colors.values()):
        raise ValueError('Invalid generated palette')
    with Image.open(image) as im:
        im = im.convert('RGB')
        im.thumbnail((64, 64))
        mean = ImageStat.Stat(im).mean
        brightness = (.2126 * mean[0] + .7152 * mean[1] + .0722 * mean[2]) / 255
    return colors, max(.48, min(.82, .40 + brightness * .48))


def rgb(color):
    return ', '.join(str(int(color[i:i+2], 16)) for i in (1, 3, 5))


def render(text, colors, alpha, image):
    # Single-pass substitutions preserve syntax and alpha values in each base file.
    roles = {
        '91b8ed': 'primary', '8bd5ca': 'primary', 'b6c8dc': 'secondary',
        'dce5ef': 'on_surface', 'f0f5f9': 'on_surface',
        '91a4b9': 'on_surface_variant', '8193a8': 'on_surface_variant',
        '101923': 'surface', '101a28': 'surface', '14202f': 'surface',
        '10212c': 'surface', '293e50': 'surface_container_high',
        '344356': 'outline_variant', '344c68': 'primary_container',
        '26394e': 'surface_container_high', '506780': 'outline',
        '719dcc': 'primary', 'ed8796': 'error', 'edb69b': 'tertiary',
        '402536': 'error_container',
    }
    token = re.compile('|'.join(roles), re.IGNORECASE)
    text = token.sub(lambda m: colors[roles[m.group().lower()]][1:], text)
    text = re.sub(r'rgba\(12, 20, 30, 0\.60\)', f'rgba({rgb(colors["surface"])}, {max(.60, alpha):.2f})', text)
    text = re.sub(r'rgba\(18, 27, 39, 0\.48\)', f'rgba({rgb(colors["surface"])}, {alpha:.2f})', text)
    text = re.sub(r'rgba\(18, 29, 42, 0\.30\)', f'rgba({rgb(colors["surface_container"])}, 0.30)', text)
    text = text.replace('--noti-bg: 18, 29, 42;', f'--noti-bg: {rgb(colors["surface"])};')
    text = text.replace('--noti-bg-alpha: 0.58;', f'--noti-bg-alpha: {max(.58, alpha):.2f};')
    for source in ('145, 184, 237', '180, 203, 228', '160, 190, 220'):
        text = text.replace(source, rgb(colors['primary']))
    text = text.replace('rgba(16, 26, 40, 0.65)',
                        f'rgba({rgb(colors["surface_container_high"])}, {max(.68, min(.78, alpha)):.2f})')
    # Fuzzel uses RGBA hex without a leading #.
    text = re.sub(r'(?m)^background=[0-9a-fA-F]{8}$',
                  'background=' + colors['surface'][1:] + f'{round(max(.65, alpha)*255):02x}', text)
    text = re.sub(r'(?m)^image=.*$', 'image=' + str(image), text)
    return text


def activate(state, base, images, metadata):
    previous = (state / 'current').resolve()
    image = images[PRIMARY]
    colors, alpha = palette(image)
    generation = Path(tempfile.mkdtemp(prefix='theme-', dir=state))
    try:
        for name in FILES:
            rendered = render((base / name).read_text(), colors, alpha, image)
            if name == 'swaylock.conf':
                rendered = re.sub(r'(?m)^image=.*$',
                                  'image=' + str(image) + '\n' + '\n'.join('image=' + output + ':' + str(images[output])
                                            for output in OUTPUTS), rendered)
            (generation / name).write_text(rendered)
        (generation / 'wallpaper').symlink_to(image)
        for output in OUTPUTS:
            (generation / ('wallpaper-' + output)).symlink_to(images[output])
        metadata = dict(metadata, palette=colors, surface_opacity=round(alpha, 2))
        (generation / 'metadata.json').write_text(json.dumps(metadata, ensure_ascii=False, indent=2))
        run('niri', 'validate', '-c', str(generation / 'niri.kdl'))
        temporary = state / 'current.new'
        temporary.unlink(missing_ok=True)
        temporary.symlink_to(generation.name)
        temporary.replace(state / 'current')
    except Exception:
        shutil.rmtree(generation)
        raise
    # Keep by identity: clock changes can make older directories look newer.
    retained = {generation.resolve(), previous}
    for old in state.glob('theme-*'):
        if old.is_dir() and old.resolve() not in retained:
            shutil.rmtree(old)
    protected = {p.resolve() for g in retained for p in g.glob('wallpaper*') if p.exists()}
    cache = state / 'images'
    if cache.exists():
        images = sorted((p for p in cache.iterdir() if p.suffix in ('.png', '.jpg', '.jpeg', '.webp')),
                        key=lambda p: p.stat().st_mtime, reverse=True)
        for old in images[min(28, RECENT_LIMIT):]:
            if old.resolve() not in protected:
                old.unlink()
    return metadata


def reload_desktop(state):
    # A lingering user manager can survive logout; only touch an active niri session.
    active = subprocess.run(['systemctl', '--user', 'is-active', '--quiet', 'niri.service']).returncode == 0
    if not active:
        return
    commands = [
        ['niri', 'msg', 'action', 'load-config-file', '--path', str(Path.home() / '.config/niri/config.kdl')],
        ['systemctl', '--user', 'try-restart', 'niri-wallpaper.service', 'niri-bar.service'],
        ['makoctl', 'reload'],
    ]
    for command in commands:
        result = subprocess.run(command, text=True, capture_output=True)
        if result.returncode:
            print('Reload warning: ' + result.stderr.strip(), file=sys.stderr)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('init', 'update', 'next', 'wallpaper', 'status'))
    args = parser.parse_args()
    state = Path(os.environ.get('NIRI_DAILY_STATE', str(Path.home() / '.local/state/niri-daily')))
    base = Path(os.environ['NIRI_THEME_BASE'])
    fallback = Path(os.environ['NIRI_FALLBACK_IMAGE'])
    state.mkdir(parents=True, exist_ok=True)
    current = state / 'current'
    if args.action == 'wallpaper':
        image = current / 'wallpaper' if (current / 'wallpaper').exists() else fallback
        command = ['swaybg', '-i', str(image), '-m', 'fill']
        for output in OUTPUTS:
            output_image = current / ('wallpaper-' + output)
            if output_image.exists():
                command += ['-o', output, '-i', str(output_image), '-m', 'fill']
        os.execvp(command[0], command)
    if args.action == 'status':
        print(json.dumps(read_json(current / 'metadata.json', {}), ensure_ascii=False, indent=2))
        return
    with (state / 'update.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = read_json(current / 'metadata.json', {})
        image = (current / 'wallpaper').resolve() if (current / 'wallpaper').exists() else fallback
        images = {output: ((current / ('wallpaper-' + output)).resolve()
                           if (current / ('wallpaper-' + output)).exists() else image)
                  for output in OUTPUTS}
        if args.action == 'init':
            activate(state, base, images, old)
            return
        today = dt.date.today().isoformat()
        if (args.action == 'update' and old.get('date') == today
                and old.get('selection_style') == 'mixed-scenery-v2'
                and all(old.get('outputs', {}).get(o, {}).get('id') for o in OUTPUTS)
                and len({old['outputs'][o]['id'] for o in OUTPUTS}) == len(OUTPUTS)):
            print('Wallpaper already selected for ' + today)
            return
        try:
            candidates = scenery_candidates()
            output_metadata = {}
            recent = old
            for output in OUTPUTS:
                images[output], selected = choose_image(state, recent, candidates)
                output_metadata[output] = {k: selected[k] for k in ('id', 'source', 'download')}
                recent = selected
            metadata = dict(output_metadata[PRIMARY], outputs=output_metadata,
                            date=today, recent_ids=recent['recent_ids'],
                            selection_style='mixed-scenery-v2', palette_output=PRIMARY)
            applied = activate(state, base, images, metadata)
        except Exception as error:
            print('Keeping the previous wallpaper: ' + str(error), file=sys.stderr)
            if not (current / 'wallpaper').exists():
                activate(state, base, {o: fallback for o in OUTPUTS}, old)
            raise SystemExit(1)
        reload_desktop(state)
        for output in OUTPUTS:
            print(output + ': ' + applied['outputs'][output]['source'])


if __name__ == '__main__':
    main()
