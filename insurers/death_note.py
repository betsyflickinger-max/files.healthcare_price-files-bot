"""Why a queue machine's worker died (Dec 2, 2026).

The start-up script (bot.py user_data) deletes the machine when the worker exits. When the worker is killed (out of
memory) it cannot write anything itself, so the machine's log simply stopped and the bot could only say "the machine
reading this file stopped". The start-up script now runs this first: it adds the worker's exit code, the kernel's
out-of-memory lines and the free memory and disk to the end of the machine's log in storage
(bot/fleet/logs/<machine>.txt, the log the Fleet check prints). Read-only towards everything else; never raises.

Run:  python insurers/death_note.py <exit code>
"""
import subprocess
import sys
import time


def lines(code, dmesg, free, disk):
    """The lines to add. code: the worker's exit code; dmesg/free/disk: command output (may be empty)."""
    why = {"137": "killed (exit 137): usually the kernel's out-of-memory killer", "-9": "killed (signal 9)",
           "143": "stopped (exit 143: terminated)"}.get(str(code), f"exited with code {code}")
    out = [f"WORKER DIED: {why}"]
    oom = [l.strip() for l in (dmesg or "").splitlines() if "out of memory" in l.lower() or "killed process" in l.lower()]
    out += ["  kernel: " + l[-300:] for l in oom[-4:]] or ["  kernel: no out-of-memory line found"]
    out += ["  memory: " + l.strip() for l in (free or "").splitlines()[1:2]]
    out += ["  disk: " + l.strip() for l in (disk or "").splitlines()[-1:]]
    return [time.strftime("%H:%M:%S ") + out[0]] + out[1:]


def sh(cmd):
    try:
        return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=30).stdout
    except Exception:
        return ""


def main():
    import requests
    from pathlib import Path
    here = Path(__file__).resolve().parent
    sys.path.insert(0, str(here)); sys.path.insert(0, str(here.parent / "bot"))
    import fleet, store
    name = requests.get("http://169.254.169.254/metadata/v1/hostname", timeout=5).text.strip()
    s3, b = store.r2()
    key = fleet.L + f"{name}.txt"
    try:
        old = s3.get_object(Bucket=b, Key=key)["Body"].read().decode(errors="replace").rstrip("\n")
    except Exception:
        old = ""
    new = lines(sys.argv[1] if len(sys.argv) > 1 else "?", sh("dmesg 2>/dev/null | tail -400"), sh("free -m"), sh("df -h / | tail -1"))
    s3.put_object(Bucket=b, Key=key, Body="\n".join(([old] if old else []) + new).encode())
    print("\n".join(new))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:   # a note must never keep a dead machine alive
        print("death note failed:", e)
