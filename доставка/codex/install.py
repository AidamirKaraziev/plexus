"""Install or check the project-local Plexus profiles. Requires Python 3.11+."""
import argparse
import hashlib
import os
from pathlib import Path
import tempfile
import tomllib

HERE = Path(__file__).resolve().parent
START = '<!-- plexus-codex '
END = '<!-- /plexus-codex -->'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def install(project, check=False):
    root = project.resolve(strict=True)
    changes = {}
    for src in [HERE / 'config.toml', *(HERE / 'agents' / (n + '.toml') for n in ('astra','sol','terra'))]:
        dst = root / '.codex' / src.relative_to(HERE)
        if dst.resolve() != dst or dst.is_symlink():
            raise ValueError(f'Ссылка вместо файла или каталога: {dst}')
        body = src.read_bytes()
        tomllib.loads(body.decode())
        marker = b'# plexus-codex '
        managed = marker + digest(body).encode() + b'\n' + body
        if dst.exists():
            old = dst.read_bytes()
            if old == managed:
                continue
            head, _, rest = old.partition(b'\n')
            if old != body and head != marker + digest(rest).encode():
                if src.name == 'config.toml':
                    cfg = tomllib.loads(old.decode())
                    wanted = tomllib.loads(body.decode())
                    agents = cfg.get('agents', {})
                    if not isinstance(agents, dict) or not agents.get('enabled', True):
                        raise ValueError(f'В {dst} агенты недоступны')
                    keys = ('model', 'model_reasoning_effort')
                    if all(cfg.get(k, wanted[k]) == wanted[k] for k in keys):
                        prefix = ''.join(f'{k} = "{wanted[k]}"\n' for k in keys if k not in cfg)
                        if prefix:
                            changes[dst] = prefix.encode() + old
                        continue
                raise ValueError(f'Сохранён пользовательский файл {dst}. Сверьте его с {src}.')
        changes[dst] = managed
    dst = root / 'AGENTS.md'
    if dst.is_symlink():
        raise ValueError(f'Ссылка вместо файла: {dst}')
    old = dst.read_bytes().decode() if dst.exists() else ''
    body = (HERE / 'rules.md').read_text(encoding='utf-8')
    block = START + digest(body.encode()) + ' -->\n' + body + END
    if START in old or END in old:
        if old.count(START) != 1 or old.count(END) != 1:
            raise ValueError('Повреждены границы блока в AGENTS.md')
        before, _, tail = old.partition(START)
        checksum, _, tail = tail.partition(' -->\n')
        previous, _, after = tail.partition(END)
        if checksum != digest(previous.encode()):
            raise ValueError('Локальные правки в блоке Plexus в AGENTS.md')
        new = before + block + after
    else:
        new = old + ('\n\n' if old else '') + block + '\n'
    if new != old:
        changes[dst] = new.encode()
    if check and changes:
        raise ValueError('Требуют установки: ' + ', '.join(map(str, changes)))
    for path, data in changes.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            tmp.write(data)
        try:
            if path.exists():
                os.chmod(tmp.name, path.stat().st_mode & 0o777)
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    print(f'Проверены astra, sol, terra. Изменено файлов: {len(changes)}.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    try:
        install(args.project, args.check)
    except (OSError, ValueError) as err:
        parser.error(str(err))
