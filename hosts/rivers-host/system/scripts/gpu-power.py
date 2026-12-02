"""Temporary DPM selection for the host's two RX 7900 XTX cards."""

import argparse
from contextlib import ExitStack
import errno
import fcntl
import os
from pathlib import Path
import re
import sys


IDENTITIES = ("529896520e6a2a91", "843943f9c1667c30")


def discover():
    devices = {}
    for card in Path("/sys/class/drm").glob("card*"):
        if not re.fullmatch(r"card\d+", card.name):
            continue
        device = (card / "device").resolve()
        try:
            identity = (device / "unique_id").read_text().strip()
        except OSError:
            continue
        if identity in IDENTITIES:
            if identity in devices:
                raise RuntimeError(f"Duplicate GPU identity: {identity}")
            devices[identity] = device
    if set(devices) != set(IDENTITIES):
        raise RuntimeError("Both expected GPUs must be present")
    return devices


def read_state(device):
    table = (device / "pp_power_profile_mode").read_text()
    active = re.search(r"^\s*(\d+)\s+(\w+)\s*\*\s*:", table, re.M)
    if not active:
        raise RuntimeError(f"Cannot parse active profile: {device.name}")
    profiles = re.findall(r"^\s*(\d+)\s+(\w+)\s*\*?\s*:", table, re.M)
    return {
        "dpm": (device / "power_dpm_force_performance_level").read_text().strip(),
        "profile": active[2],
        "profile_index": active[1],
        "indices": {name: index for index, name in profiles},
    }


def write_dpm(device, mode):
    (device / "power_dpm_force_performance_level").write_text(mode)


def select_profile(device, index, dpm):
    # SMU13 needs AUTO to clear HIGH's previous soft clock limits.
    write_dpm(device, "auto")
    write_dpm(device, "manual")
    (device / "pp_power_profile_mode").write_text(index)
    if dpm != "manual":
        write_dpm(device, dpm)


def report_status(devices):
    failed = False
    for uid, device in devices.items():
        runtime = device / "power/runtime_status"
        try:
            status = runtime.read_text().strip()
            if status == "active":
                try:
                    state = read_state(device)
                    status = f"DPM={state['dpm']}  profile={state['profile']}"
                except OSError as exc:
                    # The card can autosuspend between these reads.
                    if exc.errno != errno.EBUSY:
                        raise
                    status = runtime.read_text().strip()
                    if status == "active":
                        raise
            print(f"{device.name} [{uid}]  {status}")
        except (OSError, RuntimeError) as exc:
            print(f"{device.name} [{uid}]  {exc}", file=sys.stderr)
            failed = True
    return int(failed)


def switch(devices, mode):
    before = {uid: read_state(devices[uid]) for uid in IDENTITIES}
    profile = {"compute": "COMPUTE", "auto": "BOOTUP_DEFAULT"}.get(mode)
    dpm = "manual" if mode == "compute" else mode
    if profile and any(profile not in s["indices"] for s in before.values()):
        raise RuntimeError(f"{profile} profile must be available on both GPUs")
    touched = []
    try:
        for uid in IDENTITIES:
            device = devices[uid]
            touched.append(uid)
            if profile:
                select_profile(device, before[uid]["indices"][profile], dpm)
            else:
                write_dpm(device, mode)
        after = {uid: read_state(devices[uid]) for uid in IDENTITIES}
        for uid, state in after.items():
            if state["dpm"] != dpm or (profile and state["profile"] != profile):
                raise RuntimeError(f"Mode readback failed: {uid} {state['dpm']} {state['profile']}")
    except BaseException:
        for uid in reversed(touched):
            try:
                select_profile(devices[uid], before[uid]["profile_index"], before[uid]["dpm"])
            except Exception as exc:
                print(f"Rollback failed for {uid}: {exc}", file=sys.stderr)
        raise
    for uid, state in after.items():
        print(f"{devices[uid].name} [{uid}]  DPM={state['dpm']}  profile={state['profile']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("status", "high", "compute", "auto", "profile_standard"))
    args = parser.parse_args()
    if args.mode == "status":
        return report_status(discover())
    if os.geteuid() != 0:
        parser.error("Use gpu-power to switch modes with the scoped sudo rule")
    # Restore runtime PM only after both readbacks (or a rollback) have finished.
    with open("/run/gpu-power.lock", "a") as lock, ExitStack() as cleanup:
        fcntl.flock(lock, fcntl.LOCK_EX)
        devices = discover()
        for device in devices.values():
            control = device / "power/control"
            if control.read_text().strip() == "auto":
                cleanup.callback(control.write_text, "auto")
                control.write_text("on")
        switch(devices, args.mode)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError) as exc:
        sys.exit(f"gpu-power: {exc}")
