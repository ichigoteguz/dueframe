"""Package the Windows CPython runtime used by the Dueframe host updater."""

import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


def package(output):
    if sys.platform != 'win32':
        raise SystemExit('Build the Dueframe updater runtime with Windows CPython.')
    prefix = Path(sys.base_prefix)
    updater = Path(__file__).resolve().parent
    with ZipFile(output, 'w', compression=ZIP_DEFLATED) as bundle:
        for name in ('host.py', 'Register-Windows.ps1'):
            bundle.write(updater / name, name)
        for file in [prefix / 'python.exe', prefix / 'pythonw.exe', *prefix.glob('*.dll'), *prefix.glob('LICENSE*')]:
            bundle.write(file, f'python/{file.name}')
        for directory in ('DLLs', 'Lib'):
            for file in (prefix / directory).rglob('*'):
                relative = file.relative_to(prefix)
                if not file.is_file() or {'__pycache__', 'site-packages', 'test', 'tests', 'idlelib', 'tkinter'} & set(relative.parts):
                    continue
                bundle.write(file, 'python/' + relative.as_posix())
        if not (prefix / 'Lib' / 'encodings' / '__init__.py').is_file():
            raise SystemExit('Use the full Windows CPython installation to build the updater.')


if __name__ == '__main__':
    package(Path(sys.argv[1]))
