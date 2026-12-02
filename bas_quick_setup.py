"""Terminal-only setup. User configuration is changed only after preflight."""
import argparse
import contextlib
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import bas_clients as clients
import bas_environment as env

HERE = Path(__file__).resolve().parent
RELAY = HERE / 'bas_mcp_relay.py'
VENV = HERE / '.venv'
LOG = HERE / 'runtime' / 'install.log'
DEPENDENCIES = ('websocket', 'tomlkit')


def report(message):
    print(message, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open('a', encoding='utf-8') as stream:
        stream.write(time.strftime('%Y-%m-%d %H:%M:%S ') + message + '\n')


@contextlib.contextmanager
def setup_lock():
    """The OS releases the lock even if the installer is interrupted."""
    path = HERE / 'runtime' / 'install.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as stream:
        if path.stat().st_size == 0:
            stream.write(b'0')
            stream.flush()
        stream.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError('Настройка уже выполняется в другом окне.') from exc
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == 'nt':
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def client_available(agent):
    path = Path(agent['path'])
    if path.is_file():
        return True
    # Known client-owned directories also cover first-time MCP configuration.
    if agent['key'] == 'claude_code':
        return (clients.HOME / '.claude').is_dir()
    return path.parent.is_dir()


def select_clients(keys=None):
    if keys:
        unknown = set(keys) - {a['key'] for a in clients.AGENTS}
        if unknown:
            raise ValueError('Неизвестный клиент: ' + ', '.join(sorted(unknown)))
        selected = [a for a in clients.AGENTS if a['key'] in keys]
    else:
        selected = [a for a in clients.AGENTS if client_available(a)]
    if not selected:
        raise RuntimeError(
            'MCP-клиенты не найдены. Установите и один раз запустите '
            'Codex, Claude Code/Desktop, Cursor, Windsurf, OpenCode или ZCode. '
            'Затем снова запустите install.bat.')
    for agent in selected:
        status = clients.registration(agent)
        if status.get('error'):
            raise RuntimeError('Не удалось прочитать настройки ' + agent['label']
                               + ': ' + status['error'] + '. Файл: ' + agent['path'])
    return selected


def find_bas():
    ps = env.processes(refresh=True)
    running = [p for p in ps if p.get('Name', '').lower() == 'browserautomationstudio.exe']
    if len(running) > 1:
        raise RuntimeError('Открыто несколько BAS. Оставьте одну студию и повторите настройку.')
    info = env.discover(process_list=ps)
    # A release may sit next to a portable BAS installation, as in BAS-MCP/BAS.
    if not info['selected'] and not env.settings().get('bas_root'):
        for root in (HERE.parent / 'BAS', HERE / 'BAS'):
            info = env.discover(str(root), process_list=ps)
            if info['selected']:
                break
    install = info['selected']
    if not install:
        raise RuntimeError('BAS не найден. Запустите установленный Browser Automation Studio '
                           'и повторите install.bat. ' + (info.get('error') or ''))
    if not install['compatible']:
        raise RuntimeError('Эта версия BAS несовместима с Relay: '
                           + ', '.join(install['missing_api']))
    return install


def preflight(keys=None):
    if not RELAY.is_file():
        raise RuntimeError('Не найден bas_mcp_relay.py. Распакуйте всю папку релиза.')
    return find_bas(), select_clients(keys)


def run_checked(argv, timeout=240):
    """Keep installer output bounded, including verbose pip failures."""
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    with tempfile.TemporaryFile() as output:
        try:
            result = subprocess.run(
                [str(v) for v in argv], cwd=HERE, stdout=output,
                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                timeout=timeout, creationflags=flags)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError('Превышено время ожидания: ' + str(argv[0])) from exc
        if result.returncode:
            output.seek(0, 2)
            length = output.tell()
            output.seek(max(0, length - 3000))
            detail = output.read().decode('utf-8', errors='replace').strip()
            raise RuntimeError('Команда завершилась с кодом '
                               + str(result.returncode) + ': ' + detail)


def prepare_runtime():
    python = VENV / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    if not python.is_file():
        report('  Подготавливаю отдельное окружение Python…')
        run_checked([env.python_command(), '-m', 'venv', str(VENV)], timeout=120)
    requirements = HERE / 'requirements.txt'
    digest = hashlib.sha256(requirements.read_bytes()).hexdigest()
    stamp = VENV / '.relay-requirements.sha256'
    ready = stamp.is_file() and stamp.read_text(encoding='ascii').strip() == digest
    if ready:
        try:
            run_checked([python, '-c', 'import ' + ', '.join(DEPENDENCIES)], timeout=30)
        except RuntimeError:
            ready = False
    if not ready:
        report('  Устанавливаю зависимости. При первом запуске нужен интернет…')
        run_checked([python, '-m', 'pip', 'install', '--disable-pip-version-check',
                     '--no-input', '--retries', '2', '--timeout', '25',
                     '-r', requirements])
        run_checked([python, '-c', 'import ' + ', '.join(DEPENDENCIES)], timeout=30)
        stamp.write_text(digest, encoding='ascii')
    return python


def configure(keys, no_launch=False):
    """Run inside the private venv so all config parsers are available."""
    from bas_control import ManagedMCP
    install, agents = preflight(keys)
    report('[3/5] Проверяю запуск MCP…')
    probe = ManagedMCP()
    try:
        result = probe.start()
        report('  MCP отвечает; инструментов: ' + str(result.get('tools', 'проверены')))
    finally:
        probe.stop()

    report('[4/5] Сохраняю подключения…')
    snapshots = []
    old_settings = env.SETTINGS.read_bytes() if env.SETTINGS.exists() else None
    try:
        # Snapshot all configs before changing any of them, including absent files.
        for agent in agents:
            path = Path(agent['path'])
            snapshots.append((path, path.read_bytes() if path.exists() else None))
        for agent in agents:
            value = clients.apply(agent['key'], env.python_command(), [str(RELAY)])
            report('  ' + agent['label'] + ': настроен'
                   + ('; резервная копия: ' + value['backup'] if value.get('backup') else ''))
        settings = env.settings()
        if not settings.get('bas_root'):
            folder = Path(install['dir'])
            settings['bas_root'] = str(folder.parent.parent if folder.parent.name == 'apps' else folder)
        env.save_settings(settings)
    except BaseException:
        # Restore exact original bytes; backup files remain available for review.
        failures = []
        for path, original in reversed(snapshots):
            try:
                if original is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(original)
            except OSError as exc:
                failures.append(str(path) + ': ' + str(exc))
        try:
            if old_settings is None:
                env.SETTINGS.unlink(missing_ok=True)
            else:
                env.SETTINGS.write_bytes(old_settings)
        except OSError as exc:
            failures.append(str(env.SETTINGS) + ': ' + str(exc))
        if failures:
            report('  Не удалось полностью восстановить настройки: ' + '; '.join(failures))
        raise

    report('[5/5] Запускаю BAS…' if not no_launch else '[5/5] Настройка завершена.')
    if not no_launch and not install['running']:
        try:
            subprocess.Popen([install['studio']], cwd=install['dir'])
        except OSError as exc:
            report('  Подключения сохранены, но BAS не запустился: ' + str(exc))
            report('  Запустите Browser Automation Studio вручную.')
            return 2
    report('')
    report('ГОТОВО. Подключены: ' + ', '.join(a['label'] for a in agents) + '.')
    report('Перезапустите эти клиенты один раз, чтобы они загрузили подключение.')
    report('В BAS откройте нужный проект и редактор в режиме записи.')
    report('Панель настройки больше не нужна: MCP запускается самим клиентом.')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description='BAS Relay — настройка в терминале')
    parser.add_argument('--client', action='append', choices=[a['key'] for a in clients.AGENTS],
                        help='Настроить только этот клиент (можно повторять)')
    parser.add_argument('--check', action='store_true', help='Только поиск, без изменений')
    parser.add_argument('--no-launch', action='store_true', help='Не запускать BAS')
    parser.add_argument('--configure', action='store_true', help=argparse.SUPPRESS)
    options = parser.parse_args(argv)
    try:
        if options.configure:
            return configure(options.client, options.no_launch)
        print('BAS Relay — автоматическая настройка\n', flush=True)
        install, agents = preflight(options.client)
        if options.check:
            print('BAS: ' + install['dir'])
            print('Клиенты: ' + ', '.join(a['label'] for a in agents))
            print('Проверка поиска завершена. Файлы не изменены.')
            return 0
        with setup_lock():
            report('[1/5] BAS найден: ' + install['dir'])
            report('  Клиенты: ' + ', '.join(a['label'] for a in agents))
            report('[2/5] Подготавливаю Python и зависимости…')
            python = prepare_runtime()
            command = [str(python), '-B', '-u', str(Path(__file__).resolve()), '--configure']
            for agent in agents:
                command.extend(['--client', agent['key']])
            if options.no_launch:
                command.append('--no-launch')
            # Inherit the terminal: progress appears immediately, with no HTTP server.
            return subprocess.call(command, cwd=HERE)
    except KeyboardInterrupt:
        print('\nНастройка прервана.', file=sys.stderr)
        return 130
    except Exception as exc:
        message = 'ОШИБКА: ' + str(exc)
        if options.check:
            print(message, file=sys.stderr)
        else:
            try:
                report(message)
                print('Журнал: ' + str(LOG), file=sys.stderr)
            except OSError:
                print(message, file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
