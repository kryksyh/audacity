"""Reuse the pruned macdeployqt runtime on the trusted ARM64 development runner."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

# CMake installs the non-Qt dylibs and Crashpad first. macdeployqt signs those
# too, so include their original bytes in the key and save their signed copies.
NATIVE = ('Frameworks', 'MacOS/crashpad_handler')
RUNTIME = (*NATIVE, 'PlugIns', 'Resources/qml', 'Resources/qt.conf')
BINARY = 'MacOS/audacity'


def digest(root, paths):
    """Hash file names, symlink destinations and contents, independent of mtimes."""
    h = hashlib.sha256()

    def visit(path):
        h.update(os.fsencode(path.relative_to(root)) + b'\0')
        if path.is_symlink():
            h.update(b'L' + os.fsencode(path.readlink()) + b'\0')
        elif path.is_dir():
            for child in sorted(path.iterdir()):
                visit(child)
        else:
            with path.open('rb') as stream:
                h.update(b'F' + hashlib.file_digest(stream, 'sha256').digest())

    for name in paths:
        visit(root / name)
    return h.hexdigest()


def deployment_key(contents, qt, deploy, prune):
    # Scan the same roots as macdeployqt. Changes to QML bodies alone needn't
    # invalidate the runtime, but adding or removing an import must do so.
    scan = subprocess.check_output([
        qt / 'libexec/qmlimportscanner', '-rootPath', 'src', '-rootPath', 'muse/framework',
        '-importPath', qt / 'qml'])
    imports = sorted(json.dumps(item, sort_keys=True) for item in json.loads(scan))
    inputs = [
        digest(contents, NATIVE),
        digest(qt, ['bin/macdeployqt', 'plugins', 'qml',
                    *sorted((qt / 'lib').glob('Qt*.framework'))]),
        digest(Path.cwd(), [Path(__file__).resolve(), deploy, prune,
                            deploy.parent / 'QtDeploySupport.cmake',
                            'build.release/src/app/.qt/qml_imports/audacity_build.cmake']),
        subprocess.check_output(['xcrun', '--show-sdk-build-version'], text=True),
        subprocess.check_output(['lipo', '-archs', contents / BINARY], text=True),
        # The first line is just the path of the input executable.
        subprocess.check_output(['otool', '-L', contents / BINARY], text=True).splitlines()[1:],
        imports,
    ]
    return hashlib.sha256(json.dumps(inputs).encode()).hexdigest()


def rpaths(binary):
    commands = subprocess.check_output(['otool', '-l', binary], text=True)
    return re.findall(r'cmd LC_RPATH\s+cmdsize \d+\s+path (.+) \(offset', commands)


def save_runtime(contents, cache, key):
    # Only publish complete snapshots. Keep one runtime per local cache.
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        stage = Path(tmp)
        for name in RUNTIME:
            dst = stage / name
            dst.parent.mkdir(exist_ok=True, parents=True)
            src = contents / name
            if src.is_dir():
                shutil.copytree(src, dst, symlinks=True)
            else:
                shutil.copy2(src, dst)
        (stage / 'digest').write_text(digest(stage, RUNTIME))
        (stage / 'key').write_text(key)
        current = cache / 'runtime'
        if current.exists():
            shutil.rmtree(current)
        stage.rename(current)


def restore_runtime(contents, cache, key, qt):
    current = cache / 'runtime'
    try:
        if (current / 'key').read_text() != key:
            return False
        if (current / 'digest').read_text() != digest(current, RUNTIME):
            return False
    except (OSError, UnicodeError):
        return False

    # Keep the fresh executable, Info.plist, resources and app signature out of
    # the cache. Repeat macdeployqt's edits on this executable, then let the
    # workflow sign the complete app after all other install rules have run.
    binary = contents / BINARY
    subprocess.run(['install_name_tool', '-delete_rpath', qt / 'lib', binary], check=True)
    subprocess.run(['strip', '-x', binary], check=True)
    for name in RUNTIME:
        subprocess.run(['ditto', current / name, contents / name], check=True)
    return True


def main(prefix, deploy, prune):
    start = time.monotonic()
    contents = prefix / 'audacity.app/Contents'
    qt = Path(os.environ['QTDIR'])
    cache = Path(os.environ['AU4_QT_RUNTIME_CACHE'])
    expected = ['@loader_path/../Frameworks', '@executable_path/../Frameworks']
    key = None
    try:
        if rpaths(contents / BINARY) == [str(qt / 'lib'), *expected]:
            key = deployment_key(contents, qt, deploy, prune)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f'Cannot fingerprint Qt runtime, using full deployment ({error})')

    if key and restore_runtime(contents, cache, key, qt):
        status = 'hit'
    else:
        status = 'miss'
        for script in (deploy, prune):
            subprocess.run(['cmake', f'-DCMAKE_INSTALL_PREFIX={prefix}', '-P', script], check=True)
        if key and rpaths(contents / BINARY) == expected:
            cache.mkdir(mode=0o700, parents=True, exist_ok=True)
            save_runtime(contents, cache, key)
    print(f'Qt runtime cache {status} ({(key or "uncached")[:12]}), {time.monotonic() - start:.2f}s')


if __name__ == '__main__':
    main(*(Path(arg).resolve() for arg in sys.argv[1:]))
