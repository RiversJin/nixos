#!/usr/bin/env python3
"""Use aria2 for fresh GE-Proton downloads in Lutris's UMU zipapp."""
import os
import re
import runpy
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

runtime = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
launcher = str(runtime / "lutris/runtime/umu/umu-run")
sys.path.insert(0, launcher)
import umu

# Keep running the vendor launcher unchanged if its private API changes.
if umu.__version__ != "1.4.4":
    os.execv(launcher, [launcher, *sys.argv[1:]])

from umu import umu_proton as proton
from urllib3.exceptions import HTTPError

original = proton._fetch_proton


def fetch(env, caches, assets, pools):
    (_, sums_url), (name, url) = assets
    parts = name + ".parts"
    if (not re.fullmatch(r"GE-Proton[\w.-]+\.tar\.(gz|xz)", name)
            or not all(u.startswith("https://") for u in (url, sums_url))
            or (proton.UMU_CACHE / parts).exists()):
        return original(env, caches, assets, pools)

    try:
        response = pools[1].request("GET", sums_url)
        if response.status != 200:
            raise ValueError(f"checksum HTTP {response.status}")
        digest = next((line.split()[0] for line in response.data.decode().splitlines()
                       if line.split()[1:] == [name]), "")
        if not re.fullmatch(r"[0-9a-fA-F]{128}", digest):
            raise ValueError("missing SHA512")
        # Never expose a sparse, unfinished aria2 file to UMU's linear resume.
        with TemporaryDirectory(dir=caches[0]) as work:
            proton.log.info("Downloading %s with aria2 (up to 8 connections)", name)
            subprocess.run([
                "@aria2c@", "--no-conf", "-x8", "-s8", "-k4M",
                "--max-tries=2", "--timeout=15", "--connect-timeout=10",
                "--file-allocation=none", "--console-log-level=warn",
                "--checksum=sha-512=" + digest, "-d", work, "-o", name, url,
            ], check=True)
            (Path(work) / name).rename(caches[0] / parts)
        proton.log.info("%s: SHA512 is OK", name)
        return env
    except (OSError, ValueError, HTTPError, subprocess.CalledProcessError) as error:
        proton.log.warning("Falling back to UMU downloader (%s)", type(error).__name__)
        return original(env, caches, assets, pools)


proton._fetch_proton = fetch
runpy.run_path(launcher, run_name="__main__")
