#!/usr/bin/env python3
"""Collect modules from site-packages used by DisplayCAL."""

import os
import shutil
import subprocess as sp
import sys
import sysconfig

# Packages to collect
pkgs = {
    "numpy": ["numpy"],
    "pygame": ["pygame"],
    "netifaces": ["netifaces"],
    "google.protobuf": ["google.protobuf"],
    "pychromecast": ["pychromecast"],
    "requests": ["requests"],
    "zeroconf": ["zeroconf"],
}
if sys.platform == "win32":
    pkgs["wmi"] = ["wmi"]
if sys.platform == "darwin":
    pkgs["pyglet"] = ["pyglet"]
    pkgs["pygame"].extend(
        [
            "/Library/Frameworks/SDL_image.framework",
            "/Library/Frameworks/SDL_mixer.framework",
            "/Library/Frameworks/SDL_ttf.framework",
            "/Library/Frameworks/SDL.framework",
        ]
    )

dylibs = []


def copy(src, dst):
    if os.path.islink(src):
        os.symlink(os.readlink(src), dst)
    else:
        shutil.copy(src, dst)
        name, ext = os.path.splitext(os.path.basename(dst))
        if sys.platform == "darwin":
            # Fixup loader path
            if ext == ".so":
                for dylib in dylibs:
                    args = [
                        "install_name_tool",
                        "-change",
                        dylib,
                        "@loader_path/../../" + os.path.basename(dylib),
                        dst,
                    ]
                    print(sp.list2cmdline(args))
                    sp.call(args)
            elif ext == ".dylib":
                args = [
                    "install_name_tool",
                    "-id",
                    "@loader_path/../../" + os.path.basename(src),
                    dst,
                ]
                print(sp.list2cmdline(args))
                sp.call(args)


# Collect packages
python_lib = sysconfig.get_path("platlib")
for pkg_name in pkgs:
    data = pkgs[pkg_name]
    print("Checking for package: %s" % pkg_name)
    dylibs = filter(lambda entry: entry.endswith(".dylib"), data)
    fromlist = pkg_name.split(".")
    try:
        pkg = __import__(pkg_name, fromlist=fromlist)
    except ImportError as exception:
        print(exception)
        continue
    version = getattr(
        pkg, "__version__", getattr(pkg, "version", getattr(pkg, "VERSION", "UNKNOWN"))
    )
    if isinstance(version, tuple):
        version = ".".join(str(item) for item in version)
    dist_dir = os.path.join(
        "dist",
        "%s-%s-%s-py%i.%i"
        % (pkg_name, version, sys.platform, sys.version_info[0], sys.version_info[1]),
    )
    print("Destination: %s" % dist_dir)
    if not os.path.isdir(dist_dir):
        os.makedirs(dist_dir)
    for entry in data:
        pth = entry
        if not os.path.isabs(pth):
            pth = os.path.join(python_lib, pth)
        if pth.lower().endswith(".pth"):
            with open(pth) as pthfile:
                pth = os.path.join(os.path.dirname(pth), pthfile.read().strip())
        if not os.path.exists(pth):
            print("  Checking for module: %s" % pth)
            fromlist = entry.split(".")
            try:
                module = __import__(entry, fromlist=fromlist)
            except ImportError as exception:
                print(exception)
                continue
            filename, ext = os.path.splitext(module.__file__)
            if os.path.basename(filename) == "__init__":
                pth = os.path.dirname(filename)
                if not os.path.isdir(pth):
                    while not os.path.isfile(pth):
                        pth = os.path.dirname(pth)
                        print("  Checking for %s" % pth)
                    if not os.path.isfile(pth):
                        print("  Warning: Module not found: %s" % entry)
                        continue
            else:
                if ext in (".pyc", ".pyo"):
                    ext = ".py"
                pth = "%s%s" % (filename, ext)
        if os.path.isdir(pth):
            print("  Collecting package: %s" % pth)
            dirname = os.path.dirname(pth)
            for dirpath, _dirnames, filenames in os.walk(pth):
                for filename in filenames:
                    src = os.path.join(dirpath, filename)
                    if filename in ("unins000.exe", "unins000.dat"):
                        print("  Skipping %s" % src)
                        continue
                    name, ext = os.path.splitext(filename)
                    if ext in (".pyc", ".pyo"):
                        continue
                    dst_dir = os.path.join(dist_dir, os.path.relpath(dirpath, dirname))
                    if not os.path.isdir(dst_dir):
                        os.makedirs(dst_dir)
                    dst = os.path.join(dst_dir, filename)
                    if not os.path.isfile(dst):
                        print("  Collecting file: %s" % src)
                        copy(src, dst)
        else:
            dst = os.path.join(dist_dir, os.path.basename(pth))
            if not os.path.isfile(dst):
                print("  Collecting file: %s" % pth)
                copy(pth, dst)
