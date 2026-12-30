"""Build and verify the reviewed engine + desktop gateway distribution locally."""
import argparse
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from release_layout import ROOT, PACKAGE, digest, inventory, runtime_manifest, versions


def default_archive():
    engine, gateway = versions()
    return ROOT / "release" / f"{PACKAGE}-v{engine}-gateway-{gateway}.zip"


def sidecars(archive):
    return archive.with_suffix(".zip.sha256"), archive.with_suffix(".files.txt")


def build(archive, files):
    checksum, listing = sidecars(archive)
    if os.path.lexists(archive):
        raise FileExistsError("Version already exists; keep prior releases intact")
    with tempfile.TemporaryDirectory(dir=archive.parent) as temp:
        stage = Path(temp) / archive.name
        with ZipFile(stage, "x") as z:
            for name, path in sorted(files.items()):
                info = ZipInfo(f"{PACKAGE}/{name}")
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | (0o755 if path.suffix in {".sh", ".command"} else 0o644)) << 16
                z.writestr(info, path.read_bytes(), compress_type=ZIP_DEFLATED)
        check, names = sidecars(stage)
        check.write_text(f"{digest(stage)}  {archive.name}\n", encoding="utf-8")
        names.write_text("".join(f"{PACKAGE}/{k}\n" for k in sorted(files)), encoding="utf-8")
        verify(stage, files)
        owned = []
        try:
            for q in (check, names, stage):
                dest = archive.parent / q.name
                # A clean Git checkout includes the reviewed sidecars, not the ZIP.
                if dest != archive and os.path.lexists(dest):
                    if dest.is_symlink() or not dest.is_file() or dest.read_bytes() != q.read_bytes():
                        raise FileExistsError("Existing release metadata differs from this build")
                    continue
                os.link(q, dest)
                owned.append(dest)
        except BaseException:
            for dest in owned:
                dest.unlink(missing_ok=True)
            raise


def verify(archive, files):
    checksum, listing = sidecars(archive)
    expected = [f"{PACKAGE}/{name}" for name in sorted(files)]
    if checksum.read_text().split() != [digest(archive), archive.name]:
        raise ValueError("Archive checksum mismatch")
    if listing.read_text(encoding="utf-8").splitlines() != expected:
        raise ValueError("Distribution list mismatch")
    with ZipFile(archive) as z:
        if z.namelist() != expected:
            raise ValueError("Unexpected, missing or duplicate ZIP members")
        for info in z.infolist():
            name = info.filename[len(PACKAGE) + 1:]
            file = files[name]
            if (not stat.S_ISREG(info.external_attr >> 16)
                    or file.stat().st_size != info.file_size or z.read(info) != file.read_bytes()
                    or (file.suffix in {".sh", ".command"} and not ((info.external_attr >> 16) & 0o100))):
                raise ValueError(f"Mismatch or unsafe ZIP member: {name}")


def test_archive(archive, files):
    with tempfile.TemporaryDirectory(prefix="pda-release-") as temp:
        home = Path(temp).resolve()  # macOS spells /private/var as /var; launchers pin the real path
        root = home / PACKAGE
        with ZipFile(archive) as z:
            z.extractall(home)
        src = root / "src"
        gateway = root / "tools/desktop_gateway"
        engine, version = versions()
        runtime = gateway / "runtime" / ("v" + engine)
        runtime.mkdir(parents=True)
        shutil.copytree(src, runtime / "src")
        (runtime / "manifest.json").write_text(json.dumps(runtime_manifest(files)))
        vendor = Path(os.environ.get("PDA_TEST_VENDOR", str(Path.home() / ".local/share/ai-file-privacy-app/vendor")))
        if not vendor.is_dir():
            raise FileNotFoundError("Missing local gateway sandbox vendor for integration tests")
        shutil.copytree(vendor, gateway / "vendor", symlinks=True)
        (gateway / "python-interpreter").write_text(sys.executable + "\n")
        env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "PDA_NATIVE_RECALC") if key in os.environ}
        env.update(HOME=str(home), TMPDIR=str(home), PYTHONPATH=str(src), PYTHONDONTWRITEBYTECODE="1",
                   PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PDA_PYTHON=sys.executable, HOOK_PATH=str(gateway / "desktop_hook.py"))
        def run(*args):
            subprocess.run([sys.executable, "-B", *args], cwd=root, env=env, check=True)
        run("-c", "import pathlib,sys,privacy_data_agent as p; "
            "assert pathlib.Path(p.__file__).is_relative_to(pathlib.Path(sys.argv[1])) and p.__version__==sys.argv[2]",
            str(src), engine)
        run("-I", "-c", "import sys; sys.path.insert(0,sys.argv[1]); import desktop_privacy as d; "
            "d.safe.verify_engine(); assert d.rpc({'id':1,'method':'initialize'})['result']['serverInfo']['version']==sys.argv[2]",
            str(gateway), version)
        pytest = ("-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=short", "-c", str(root / "pyproject.toml"))
        # Only the test harness and synthetic fixtures are external to the package.
        # Resolve relative fixtures and UI paths inside this extracted tree.
        tests = root / "tests"
        tests.mkdir()
        for test in (ROOT / "tests").glob("*.py"):
            shutil.copyfile(test, tests / test.name)
        (tests / "fixtures").mkdir()
        for fixture in ("golden_sample.xlsx", "hr_sample.csv"):
            shutil.copyfile(ROOT / "tests/fixtures" / fixture, tests / "fixtures" / fixture)
        for helper in ("release_layout.py", "verify_release.py", "deploy_gateway.py", "release-files.txt"):
            shutil.copyfile(ROOT / "tools" / helper, root / "tools" / helper)
        run(*pytest, str(tests))
        run(*pytest, str(gateway))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", action="store_true", help="Create a new release and verify its content")
    parser.add_argument("--isolated", action="store_true", help="Test reviewed sources in a disposable package without changing releases")
    parser.add_argument("archive", nargs="?", type=Path)
    args = parser.parse_args()
    if args.isolated:
        if args.build or args.archive:
            parser.error("--isolated cannot be combined with --build or an archive")
        files = inventory()
        with tempfile.TemporaryDirectory(prefix="pda-source-check-") as temp:
            archive = Path(temp) / default_archive().name
            build(archive, files)
            test_archive(archive, files)
        print("PASS: isolated engine and gateway tests; existing releases unchanged")
        return
    if args.build and args.archive:
        parser.error("Build names are derived from the engine and gateway versions")
    files = inventory()
    archive = args.archive.resolve() if args.archive else default_archive()
    if args.build:
        build(archive, files)
    verify(archive, files)
    if not args.build:
        test_archive(archive, files)
    print("PASS:", archive.name, "content verified" if args.build else "verified with engine and gateway tests")


if __name__ == "__main__":
    main()
