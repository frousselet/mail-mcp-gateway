"""Gather what the gateway runs on that the distroless base lacks.

Run by the Dockerfile, in a stage of the official Python image, as

    python runtime_files.py BASE OUT PATH... [--scan PATH...]

BASE holds the distroless base image (unpacked); OUT receives the files, as a
tree to copy to the root of the final image. Each PATH, a file or a folder,
is copied into OUT as it is; those after --scan are not (the image gets them
from another stage). Every ELF file in them all (programs, libraries, Python
extensions) is passed to ldd: each shared library it needs from the system
(/usr/lib or /lib) and that the base lacks is copied too, with the copyright
file of its Debian package. A library that ldd cannot find stops the build
(the image would fail at run time instead), unless a file of that name is
among those PATHs: the package that ships it loads it itself.

The distroless base has no ld.so.cache: the loader looks in its default
folders only, /usr/lib/<multiarch> among them, where the libraries copied
here are. libpython, which the official image keeps in /usr/local/lib, gets a
link there for the same reason.
"""

import os
import re
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

LINE = re.compile(r"^\s*(\S+) => (.+?)(?: \(0x[0-9a-f]+\))?$")


def is_elf(path: Path) -> bool:
    try:
        with path.open("rb") as file:
            return file.read(4) == b"\x7fELF"
    except OSError:
        return False


def needs(path: Path) -> tuple[set[str], set[str]]:
    """The libraries ldd finds for an ELF file, and those it cannot find."""
    done = subprocess.run(["ldd", str(path)], capture_output=True, text=True, check=False)
    found, missing = set(), set()
    for line in done.stdout.splitlines():
        match = LINE.match(line)
        if not match:
            continue  # the vDSO, the loader itself, "statically linked"
        name, where = match.groups()
        if where == "not found":
            missing.add(name)
        elif where.startswith("/"):
            found.add(where)
    return found, missing


def in_base(base: Path, library: str) -> bool:
    """Whether the base has this library: /lib is /usr/lib on both sides."""
    tail = library.removeprefix("/usr")
    return any((base / prefix.lstrip("/") / tail.lstrip("/")).exists() for prefix in ("/", "/usr"))


def copy(source: str, out: Path) -> None:
    """Copy a file or a link, with the folders above it; /lib is /usr/lib."""
    where = "/usr" + source if source.startswith(("/lib/", "/lib64/")) else source
    target = out / where.lstrip("/")
    target.parent.mkdir(parents=True, exist_ok=True)
    if not os.path.lexists(target):
        shutil.copy2(source, target, follow_symlinks=False)


def copyright_of(library: str) -> str | None:
    done = subprocess.run(["dpkg-query", "-S", library], capture_output=True, text=True,
                          check=False)
    if done.returncode != 0:
        return None
    package = done.stdout.split(":", 1)[0].strip()
    notice = f"/usr/share/doc/{package}/copyright"
    return notice if os.path.exists(notice) else None


def main() -> None:
    base, out, *paths = sys.argv[1:]
    base_path, out_path = Path(base), Path(out)
    scanned = paths[paths.index("--scan") + 1:] if "--scan" in paths else []
    copied_as_is = paths[:len(paths) - len(scanned) - (1 if "--scan" in paths else 0)]
    elves: list[Path] = []
    for given in copied_as_is + scanned:
        source = Path(given)
        if source.is_dir():
            if given in copied_as_is:
                shutil.copytree(source, out_path / given.lstrip("/"), symlinks=True,
                                dirs_exist_ok=True)
            elves += [p for p in source.rglob("*") if p.is_file() and not p.is_symlink()
                      and is_elf(p)]
        else:
            if given in copied_as_is:
                target = out_path / given.lstrip("/")
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target, follow_symlinks=False)
                if source.resolve() != source:
                    copy(str(source.resolve()), out_path)
            if is_elf(source.resolve()):
                elves.append(source.resolve())

    # A package may load its own libraries itself, in order, by path (as
    # llama-cpp-python does): a name ldd misses is fine if one of them has it.
    own = {p.name for given in copied_as_is + scanned if Path(given).is_dir()
           for p in Path(given).rglob("*")}
    wanted: set[str] = set()
    for elf in elves:
        found, missing = needs(elf)
        missing -= own
        if missing:
            sys.exit(f"{elf}: {', '.join(sorted(missing))} not found")
        wanted |= {lib for lib in found
                   if lib.startswith(("/usr/lib/", "/lib/", "/lib64/"))}

    copied = sorted(lib for lib in wanted if not in_base(base_path, lib))
    for library in copied:
        copy(library, out_path)
        real = os.path.realpath(library)
        if real != library:
            copy(real, out_path)
        notice = copyright_of(real) or copyright_of(library)
        if notice:
            copy(notice, out_path)

    multiarch = sysconfig.get_config_var("MULTIARCH")
    library = sysconfig.get_config_var("INSTSONAME")  # libpython3.12.so.1.0
    if multiarch and library:
        link = out_path / "usr/lib" / multiarch / library
        link.parent.mkdir(parents=True, exist_ok=True)
        if not os.path.lexists(link):
            link.symlink_to(Path(sysconfig.get_config_var("LIBDIR")) / library)

    for library in copied:
        print("added", library)


if __name__ == "__main__":
    main()
